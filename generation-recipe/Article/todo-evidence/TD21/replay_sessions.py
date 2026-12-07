"""Replay private EV travel and charging and compare both public meter resolutions."""
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PILOT = ROOT / 'Article/pilot/2026-12-04-households'
sys.path.insert(0, str(PILOT))
from generate_household_loads import inputs, SEED, START
from production_activity import resident_days
from production_travel import CAPTURES, render_ev

N = 1578240
T0 = 1420099200
POWER_TOL = .050001
ENERGY_TOL = .005001


def read_meter(path, step):
    frame = pd.read_csv(path, usecols=['TIMESTAMP_UTC', 'PRIVATE_EV'])
    assert np.array_equal(frame.TIMESTAMP_UTC, T0 + step * np.arange(N * 60 // step)), path
    values = frame.PRIVATE_EV.to_numpy()
    assert np.isfinite(values).all() and (values >= 0).all(), path
    return values


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main():
    homes = inputs()
    days = [START + timedelta(days=i) for i in range(N // 1440)]
    times = pd.date_range('2015-01-01T08:00Z', periods=N, freq='min')
    rows, results = [], {}
    for home, (_, capture_file) in CAPTURES.items():
        rec = homes[home]
        values = rec['values']
        *_, trips = resident_days(rec, days, SEED)
        replay, trips, sessions = render_ev(values, times, trips)
        assert len(trips) == len(sessions)
        prefix = ROOT / 'final_final' / f'house{home[-2:]}'
        power_file = prefix.with_name(prefix.name + '-power.csv')
        energy_file = prefix.with_name(prefix.name + '-energy.csv')
        power, energy = read_meter(power_file, 60), read_meter(energy_file, 900)
        q_replay = replay.reshape(-1, 15).sum(axis=1) / 60
        p_residual = np.abs(replay - power)
        q_residual = np.abs(q_replay - energy)
        assert p_residual.max() <= POWER_TOL, (home, float(p_residual.max()), int(p_residual.argmax()))
        assert q_residual.max() <= ENERGY_TOL, (home, float(q_residual.max()), int(q_residual.argmax()))
        covered = np.zeros(N, dtype=bool)
        battery = values['EV usable capacity (kWh)']
        eff = values['EV battery-side kWh/km'] / values['EV wall-side kWh/km']
        home_rows = []
        for index, (trip, session) in enumerate(zip(trips, sessions), 1):
            start, end = session['start'], session['end']
            stop = trips[index]['start'] if index < len(trips) else N
            assert trip['start'] <= start == trip['end'] <= end <= stop
            assert not covered[start:end].any() and not power[trip['start']:start].any()
            covered[start:end] = True
            assert abs(trip['start_kwh'] - battery) < 1e-8
            battery -= trip['electric_km'] * values['EV battery-side kWh/km']
            assert abs(battery - trip['return_kwh']) < 1e-8
            wh = float(power[start:end].sum() / 60)
            expected = session['meter_kwh'] * 1000
            assert abs(wh - expected) <= (end - start) * POWER_TOL / 60 + 1e-8
            battery += expected / 1000 * eff
            assert abs(battery - session['end_kwh']) < 1e-8
            assert -1e-8 <= battery <= values['EV usable capacity (kWh)'] + 1e-8
            assert session['meter_kwh'] <= session['requested_kwh'] + 1e-8
            # Edge quarters can include other sessions. Read each complete quarter
            # against the sum of all replayed minutes; never apportion its rounded value.
            touched = q_residual[start // 15:(end + 14) // 15] if end > start else np.array([])
            gap = session['requested_kwh'] - session['meter_kwh']
            home_rows.append(dict(home_id=home, session=index, trip_kind=trip['kind'],
                   start_utc=int(T0 + start * 60), start_local=times[start].tz_convert('Etc/GMT+8').isoformat(),
                   end_utc_exclusive=int(T0 + end * 60), minutes=end-start,
                   requested_Wh=session['requested_kwh'] * 1000, replayed_Wh=expected,
                   released_minute_meter_Wh=wh, meter_minus_replay_Wh=wh-expected,
                   max_minute_error_W=float(p_residual[start:end].max(initial=0)),
                   max_overlapping_quarter_error_Wh=float(touched.max(initial=0)),
                   interrupted=bool(gap > 1e-8), ending_battery_kWh=battery))
        assert not power[~covered].any() and not replay[~covered].any()
        rows.extend(home_rows)
        results[home] = dict(sessions=len(sessions), delivering=sum(bool(r['replayed_Wh'] > 1e-8) for r in home_rows),
             interrupted=sum(r['interrupted'] for r in home_rows),
             replayed_kWh=float(replay.sum()/60000), released_quarter_kWh=float(energy.sum()/1000),
             max_session_error_Wh=max(abs(r['meter_minus_replay_Wh']) for r in home_rows),
             max_minute_error_W=float(p_residual.max()), max_quarter_error_Wh=float(q_residual.max()),
             minute_sha256=digest(power_file), quarter_sha256=digest(energy_file),
             capture_sha256=digest(PILOT / 'ev' / capture_file))
    pd.DataFrame(rows).to_csv(HERE / 'sessions.csv', index=False, float_format='%.10f')
    (HERE / 'session-replay.json').write_text(json.dumps(dict(
        seed=SEED, minute_rows_per_home=N, quarter_rows_per_home=N//15,
        workbook_sha256=digest(ROOT / 'final_dataset/Synthoria Home Inputs.xlsx'), homes=results),
        indent=2, allow_nan=False) + '\n')


if __name__ == '__main__':
    main()
