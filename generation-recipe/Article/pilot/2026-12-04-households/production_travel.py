"""Household travel, illness and meter-side charging for the production generator."""
from datetime import date, timedelta
from functools import lru_cache
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from appliance_schedule import _rng
from routines import intervals

ROOT = Path(__file__).resolve().parent
CAPTURES = {
    'SYN-H05': (7621975, 'Outlander-Charging_Profile-original.csv'),
    'SYN-H18': (7622013, 'model3-original.csv'),
    'SYN-H50': (7622023, 'prius-prime-original.csv'),
}
DAYS = {'Mon': 0, 'Tue': 1, 'Wed': 2, 'Thu': 3, 'Fri': 4, 'Sat': 5, 'Sun': 6}


def paid_shift(person, weekday):
    patterns = str(person['Usual workdays']).split(' / ')
    periods = str(person['Paid work periods']).split(' / ')
    for index, pattern in enumerate(patterns):
        days = set()
        for part in pattern.split(', '):
            pair = part.split('–')
            if pair[0] in DAYS:
                days.update(range(DAYS[pair[0]], DAYS[pair[-1]] + 1))
        if weekday in days:
            return intervals(periods[min(index, len(periods) - 1)])
    return []


@lru_cache(maxsize=512)
def illnesses(resident, year, seed):
    rng = _rng(seed, resident, year, 'illness')
    start = date(year, 1, 1)
    count = (date(year + 1, 1, 1) - start).days
    return {start + timedelta(days=int(i)): rng.random() < .10
            for i in rng.choice(count, min(count, rng.poisson(2)), replace=False)}


@lru_cache(maxsize=3)
def capture(home):
    file_id, name = CAPTURES[home]
    directory = ROOT / 'ev'
    meta = json.loads((directory / 'official-dataset-metadata.json').read_text())
    info = next(f['dataFile'] for f in meta['data']['latestVersion']['files']
                if f['dataFile']['id'] == file_id)
    path = directory / name
    if hashlib.md5(path.read_bytes()).hexdigest() != info['checksum']['value']:
        raise ValueError(f'Profile checksum mismatch: {name}')
    f = pd.read_csv(path)
    power = f['Real Power Avg (kW)'].to_numpy()
    if not (pd.to_datetime(f['Date Time']).diff().iloc[1:] == pd.Timedelta(minutes=1)).all():
        raise ValueError(f'Irregular profile timestamps: {name}')
    if not np.isfinite(power).all() or min(power) < 0 or max(power) <= 0:
        raise ValueError(f'Invalid power in {name}')
    return power / power.max()


def charging_session(shape, peak, required):
    """Stretch/compress cumulative measured energy in time, keeping mean kW bounded."""
    if required <= 0:
        return np.array([])
    power = shape * peak
    scale = required * 60 / power.sum()
    end = len(power) * scale
    edges = np.minimum(np.arange(int(np.ceil(end)) + 1), end)
    cumulative = np.r_[0., np.cumsum(power)] * scale
    return np.maximum(0., np.diff(np.interp(edges / scale, np.arange(len(cumulative)), cumulative)))


def city_trip(day, home, seed):
    monday = day - timedelta(days=day.weekday())
    rng = _rng(seed, home, monday, 'weekend' if day.weekday() >= 5 else 'weekday')
    eligible = range(5, 7) if day.weekday() >= 5 else range(5)
    if rng.random() < (.5 if day.weekday() >= 5 else .05):
        # Caller places the outing in the first feasible day of the seeded preference order.
        return list(rng.permutation(list(eligible))), float(rng.triangular(50, 60, 70))
    return [], 0.


def feasible_start(available, duration, preferred=13*60):
    # Candidate intervals may include the usual away block for medical appointments
    # only after the illness override has cancelled that resident's normal schedule.
    edges = np.diff(np.r_[False, available, False].astype(int))
    candidates = [int(np.clip(preferred, a, b-duration)) for a,b in
                  zip(np.flatnonzero(edges==1), np.flatnonzero(edges==-1)) if b-a>=duration]
    return min(candidates, key=lambda i: abs(i-preferred)) if candidates else None


def render_ev(home, times, trips, initial_kwh=None):
    """Simulate a continuous grid. Trips use absolute row offsets and ordered leg distances."""
    hid = home['Synthoria home ID']
    power = np.zeros(len(times))
    if hid not in CAPTURES:
        return power, [], []
    usable = home['EV usable capacity (kWh)']
    soc = usable if initial_kwh is None else initial_kwh
    battery = home['EV battery-side kWh/km']
    wall = home['EV wall-side kWh/km']
    efficiency = battery / wall
    peak = home['Home charging (kW)']
    ordered = sorted(trips, key=lambda e:e['start'])
    sessions = []
    for i, trip in enumerate(ordered):
        if i and trip['start'] < ordered[i-1]['end']:
            raise ValueError(f'Overlapping vehicle trips: {hid}')
        electric = min(sum(trip['legs']), soc / battery)
        gas = max(0., sum(trip['legs']) - electric)
        if home['BEV count'] and gas > 1e-7:
            raise ValueError(f'{hid} BEV insufficient charge at {times[trip["start"]]}')
        trip['start_kwh'] = soc
        soc = max(0., soc - electric * battery)
        trip.update(electric_km=electric, gasoline_km=gas, return_kwh=soc)
        required = (usable-soc)/efficiency
        wave = charging_session(capture(hid), peak, required)
        first = trip['end']
        stop = ordered[i+1]['start'] if i+1<len(ordered) else len(times)
        delivered = wave[:max(0, stop-first)]
        power[first:first+len(delivered)] = delivered * 1000
        meter = delivered.sum()/60
        soc = min(usable, soc + meter*efficiency)
        sessions.append(dict(start=first, end=first+len(delivered), requested_kwh=required,
                             meter_kwh=meter, end_kwh=soc))
    return power, ordered, sessions
