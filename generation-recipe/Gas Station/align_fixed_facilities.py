"""Build fixed UTC−08:00 Grasshoppers and public parking profiles for the DS21 run."""
import argparse
import csv
import hashlib
import json
from datetime import timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SOURCE = HERE / 'Generated'
COLD = ['freezer', 'ref_comp', 'ref_fan']
PORTS = [f'port_{n}_kw' for n in range(1, 5)]
R2 = Path('/Volumes/ai/datasets/SFU-EVP/R2')
DEST = ROOT / 'final_dataset' / 'facilities-fixed'
CALENDAR = ROOT / 'Sawmill' / 'Generated' / 'operating-calendar.csv'
UTC = pd.date_range('2015-01-01T08:00:00Z', '2018-01-01T08:00:00Z', inclusive='left', freq='min')
FIXED = timezone(timedelta(hours=-8))
LOCAL = UTC.tz_convert(FIXED)
CIVIL = UTC.tz_convert('America/Vancouver')
N = len(UTC)
STEP = 90_000
SEED_STATE = {'bit_generator': 'PCG64', 'state': {'state': 81307398466086148766158787035341643438,
              'inc': 168836472621137471080527522269692078541}, 'has_uint32': 0, 'uinteger': 3251509191}
WORKER_SEED = 20261205


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check(flag, message):
    if not flag:
        raise ValueError(message)


def minute_labels(start, end):
    seconds = UTC[start:end].tz_localize(None).to_numpy(dtype='datetime64[s]')
    utc_text = np.char.add(np.datetime_as_string(seconds, unit='s'), 'Z')
    fixed = np.datetime_as_string(seconds - np.timedelta64(8,'h'), unit='s')
    return utc_text, np.char.add(np.char.replace(fixed, 'T', ' '), '-08:00')


def write_minutes(path, data):
    for lo in range(0, N, STEP):
        hi = min(lo+STEP, N)
        chunk = pd.DataFrame({k: values[lo:hi] for k, values in data.items()})
        utc_text, local_text = minute_labels(lo, hi)
        chunk.insert(0, 'datetime_local', local_text)
        chunk.insert(0, 'timestamp_utc', utc_text)
        chunk.to_csv(path, index=False, mode='w' if lo == 0 else 'a', header=lo == 0, float_format='%.9f')


def store_profile(stage):
    # Recompute the same median refrigeration minute-of-day profile used by the donor generator.
    files = sorted((HERE/'SolarPlus-Optimizer-main'/'historical-data').glob('*.csv'))
    pieces = [pd.read_csv(path, usecols=[0,1,2,3,4], index_col=0) for path in files]
    channels = pd.concat(pieces).sort_index() / 1000
    channels.index = pd.to_datetime(channels.index, utc=True).tz_convert('America/Los_Angeles')
    cold = channels[COLD].sum(axis=1, min_count=3)
    med = cold.where(cold > 0).groupby(cold.index.hour*60+cold.index.minute).median()
    pattern = med.reindex(range(1440)).interpolate(limit_direction='both').to_numpy()
    check(np.isfinite(pattern).all() and pattern.min()>0, 'Missing refrigeration template')
    historical = pd.read_csv(SOURCE/'grasshoppers-minute.csv.gz')
    check(pd.DatetimeIndex(pd.to_datetime(historical.utc,utc=True)).equals(UTC), 'Store input clock')
    cw = (CIVIL.hour*60 + CIVIL.minute).to_numpy()
    # Use source export precision in separating the two components; retain chronological core.
    core = np.round(pattern[cw],8)
    extra = historical.station_kw.to_numpy() - core
    opened = (cw>=300)&(cw<1380)
    check(abs(extra[~opened]).max() < 1.1e-8 and extra.min()>-1.1e-8, 'Store separation failed')
    active_i = np.flatnonzero(opened)
    fixed_i = ((CIVIL[opened].tz_localize(None) - LOCAL[0].tz_localize(None)).total_seconds()/60).to_numpy(dtype=int)
    check(len(np.unique(fixed_i))==len(fixed_i) and np.all((fixed_i>=0)&(fixed_i<N)), 'Store schedule overlap')
    retail = np.zeros(N)
    retail[fixed_i] = np.maximum(extra[active_i],0.)
    fixed_clock = np.arange(N)%1440
    check(not retail[(fixed_clock<300)|(fixed_clock>=1380)].any(), 'Off-hours increment')
    station = core + retail
    totals = {}
    for y in (2015,2016,2017):
        mask = LOCAL.year==y
        drift = abs(station[mask].sum()-historical.station_kw[mask].sum())/60
        check(drift<1e-5, 'Store annual load changed')
        totals[str(y)] = {'fixed_kwh':float(station[mask].sum()/60), 'baseline_kwh':float(historical.station_kw[mask].sum()/60)}
    write_minutes(stage/'grasshoppers-minute.csv', {'station_kw':station,'refrigeration_kw':core,'opening_increment_kw':retail})
    report = dict(annual=totals, scheduled_minutes_relocated=int((fixed_i!=active_i).sum()),
                  max_closed_increment_kw=0.0, baseline_source_sha256=sha(SOURCE/'grasshoppers-minute.csv.gz'),
                  solarplus_cooling_sources_sha256={f.name:sha(f) for f in files})
    return station, report


def source_templates(directory):
    cols = ['session_id','station_id','port_no','energy','total_charging_duration','total_session_duration','start_ts','end_ts']
    sessions = pd.read_csv(directory/'Sessions.csv',usecols=cols)
    stations = pd.read_csv(directory/'Stations.csv',usecols=['station_id','port_no','level'])
    sessions = sessions.merge(stations[stations.level=='L2'][['station_id','port_no']].drop_duplicates())
    secs = pd.to_timedelta(sessions.total_charging_duration,errors='coerce').dt.total_seconds()
    mins = np.ceil(secs/60)
    rate = 60*sessions.energy/mins
    sessions = sessions.assign(active=mins,rate=rate)
    subset = sessions[(secs>0)&(secs<=sessions.end_ts-sessions.start_ts)&(mins<=360)&(rate>0)&(rate<=6.6)].copy()
    duration = np.ceil(pd.to_timedelta(subset.total_session_duration,errors='coerce').dt.total_seconds()/60)
    subset['dwell'] = np.maximum(subset.active, duration.fillna(subset.active)).astype(int)
    flagged = set(pd.read_csv(directory/'Anomalies.csv',usecols=['session_id']).session_id)
    subset['worker_ok'] = ~subset.session_id.isin(flagged)
    return subset.reset_index(drop=True)


def replay_public(templates):
    # Same RNG state, candidate weights, rejection order, and eligibility vectors as the issued scenario.
    rng = np.random.default_rng()
    rng.bit_generator.state = SEED_STATE
    minutes = templates.active.to_numpy(dtype=int)
    rates = templates.rate.to_numpy()
    old = pd.read_csv(SOURCE/'public-ev-minute.csv.gz')
    check(pd.DatetimeIndex(pd.to_datetime(old.utc,utc=True)).equals(UTC), 'EV input clock')
    hour = CIVIL.hour.to_numpy()
    weights = np.select([(hour>=15)&(hour<22),(hour>=12)&(hour<15),hour>=22],[1.,.2,.14],default=.025)
    weights /= weights.sum()
    visits = []
    max_error = 0.
    for port,target in enumerate([.4,.35,.35,.1]):
        register = []
        simulated = np.zeros(N)
        remaining = round(target*N)
        while remaining:
            for start in rng.choice(N, size=5000, p=weights):
                eligible = np.flatnonzero(minutes<=remaining) if remaining<360 else None
                k = int(rng.choice(eligible) if eligible is not None else rng.integers(len(minutes)))
                end = start + minutes[k]
                if end<=N and not simulated[start:end].any():
                    simulated[start:end] = rates[k]
                    register.append((int(start),k))
                    remaining -= minutes[k]
                    if not remaining:
                        break
        err = float(abs(simulated-old[PORTS[port]].to_numpy()).max())
        check(err < 5.2e-10,'EV baseline replay changed on port '+str(port+1))
        max_error = max(err,max_error)
        visits.append(sorted(register))
    return visits, max_error


def parking_profiles(stage, directory):
    templates = source_templates(directory)
    minutes = templates.active.to_numpy(dtype=int)
    rates = templates.rate.to_numpy()
    dwell = templates.dwell.to_numpy(dtype=int)
    old_visits, max_error = replay_public(templates)
    power = np.zeros((N,4))
    occupancy = np.zeros((N,4),dtype=bool)
    worker_power = np.zeros(N)
    worker_present = np.zeros(N,dtype=np.int8)
    events = []
    dst_shifts = 0
    fixed_delays = []
    def reserve(port,k,start,end,cohort,desired,old_start=None):
        stop = start + minutes[k]
        check(0<=start<stop<=end<=N and not occupancy[start:end,port].any(), 'Overlapping parking/charge')
        power[start:stop,port] = rates[k]
        occupancy[start:end,port] = True
        if cohort=='external_worker':
            worker_power[start:stop] += rates[k]
            worker_present[start:end] += 1
        events.append((start,end,stop,port,k,cohort,desired,old_start))
    for p,visits in enumerate(old_visits):
        aligned=[]
        previous_end=0
        for old_start,k in visits:
            wanted = old_start + int(CIVIL[old_start].dst().total_seconds()/60)
            start = max(wanted,previous_end)
            previous_end = start+minutes[k]
            check(previous_end<=N, 'Carryover past study end')
            aligned.append((old_start,k,wanted,start))
            dst_shifts += int(wanted!=old_start)
            fixed_delays.append(start-wanted)
        for i,(old_start,k,wanted,start) in enumerate(aligned):
            following = aligned[i+1][3] if i+1<len(aligned) else N
            # An idle parking tail yields to the next already-confirmed charging reservation.
            end = min(start+dwell[k],following)
            reserve(p,k,start,end,'public',wanted,old_start)
    public_energy = power.sum(axis=0)/60
    calendar = pd.read_csv(CALENDAR)
    check(len(calendar)==N//1440 and (pd.to_datetime(calendar.local_date).dt.date.to_numpy()==LOCAL[::1440].date).all(), 'Staffing calendar mismatch')
    rng = np.random.default_rng(WORKER_SEED)
    admitted = attempted = 0
    eligible = np.flatnonzero(templates.worker_ok)
    for day in np.flatnonzero(calendar.staffed_workday):
        if rng.random()>=.5: continue
        attempted += 1
        start = int(day)*1440+390
        end = start+480
        free = np.flatnonzero(~occupancy[start:end,:].any(axis=0))
        if len(free):
            p = int(rng.choice(free))
            k = int(rng.choice(eligible))
            reserve(p,k,start,end,'external_worker',start)
            admitted += 1
    parked = occupancy.sum(axis=1)
    active = (power>0).sum(axis=1)
    check(np.all(active<=parked) and max(parked)<=4 and power.min()>=0 and power.max()<=6.6,
          'Stall or port limit')
    counts = np.array([((power[:,p]>0).sum()) for p in range(4)])
    check(int(counts.sum())==sum(x[2]-x[0] for x in events) and int(parked.sum())==sum(x[1]-x[0] for x in events),
          'Session durations and minute counts differ')
    check(np.isclose(power.sum()/60, sum((e[2]-e[0])*rates[e[4]]/60 for e in events),rtol=1e-12), 'Energy conservation')
    lot = power.sum(axis=1)
    data = {name:power[:,p] for p,name in enumerate(PORTS)}
    data.update(lot_kw=lot,occupied_stalls=parked,active_ports=active,external_worker_stalls=worker_present,
                external_worker_kw=worker_power)
    write_minutes(stage/'public-ev-minute.csv',data)
    def clock(i,zone):
        dt=UTC[0].to_pydatetime()+timedelta(minutes=int(i))
        return dt.strftime('%Y-%m-%dT%H:%M:%SZ') if zone=='utc' else dt.astimezone(FIXED).strftime('%Y-%m-%d %H:%M:%S-08:00')
    with (stage/'public-ev-sessions.csv').open('w',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(['timestamp_utc','datetime_local','visit_id','cohort','port','charging_end_utc','parking_end_utc',
                         'charge_minutes','park_minutes','power_kw','energy_kwh','baseline_start_utc','requested_fixed_start_utc','template_index'])
        for n,(start,end,stop,p,k,cohort,requested,old) in enumerate(sorted(events),1):
            writer.writerow([clock(start,'utc'),clock(start,'local'),f'EVVIS-{n:05d}',cohort,p+1,clock(stop,'utc'),clock(end,'utc'),
                             stop-start,end-start,f'{rates[k]:.12f}',f'{(stop-start)*rates[k]/60:.12f}',
                             '' if old is None else clock(old,'utc'),clock(requested,'utc'),k])
    report = dict(historical_replayed_sessions=sum(map(len,old_visits)),max_baseline_port_error_kw=max_error,
        target_templates=len(templates),worker_eligible_templates=len(eligible),replayed_public_energy_kwh_per_port=public_energy.tolist(),
        dst_public_starts_relocated=dst_shifts,queuing_delay_count=sum(int(d>0) for d in fixed_delays),
        max_queue_delay_min=int(max(fixed_delays)),
        staffed_days=int(calendar.staffed_workday.sum()),proposed_worker_visits=attempted,accepted_worker_visits=admitted,
        denied_worker_visits=attempted-admitted,worker_energy_kwh=float(worker_power.sum()/60),
        parked_port_minutes=int(parked.sum()),active_port_minutes=int(active.sum()),maximum_occupied_stalls=int(parked.max()),
        maximum_charging_ports=int(active.max()),maximum_port_kw=float(power.max()),peak_lot_kw=float(lot.max()),
        active_fraction_by_port=(counts/N).tolist(),parked_fraction_by_port=occupancy.mean(axis=0).tolist(),
        source_sha256={f.name:sha(f) for f in [SOURCE/'public-ev-minute.csv.gz',CALENDAR]+[directory/n for n in ('Sessions.csv','Stations.csv','Anomalies.csv')]},
        annual={str(y):dict(lot_kwh=float(lot[LOCAL.year==y].sum()/60),worker_kwh=float(worker_power[LOCAL.year==y].sum()/60)) for y in (2015,2016,2017)})
    return data,report


def verify_minute_file(path, data):
    idx=0
    for chunk in pd.read_csv(path,chunksize=STEP):
        end=idx+len(chunk)
        utc_text, local_text = minute_labels(idx,end)
        check(list(chunk.columns[:2])==['timestamp_utc','datetime_local'] and
              np.array_equal(chunk.timestamp_utc,utc_text) and np.array_equal(chunk.datetime_local,local_text),
              f'{path.name}: readback clock differs at {idx}')
        for name,arr in data.items():
            check(np.allclose(chunk[name],arr[idx:end],rtol=0,atol=5.2e-10), f'{path.name}: {name} readback differs at {idx}')
        if 'station_kw' in data:
            check(np.allclose(chunk.station_kw,chunk.refrigeration_kw+chunk.opening_increment_kw,rtol=0,atol=1.1e-9),
                  'Exported refrigeration and retail channels do not add to the meter')
        idx=end
    check(idx==N, f'{path.name}: wrong number of rows')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir',type=Path,default=DEST)
    parser.add_argument('--ev-source',type=Path,default=R2)
    args=parser.parse_args()
    out=args.output_dir
    out.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=out,prefix='.store-ev-') as tmp:
        stage=Path(tmp)
        station,store=store_profile(stage)
        ev,parking=parking_profiles(stage,args.ev_source)
        verify_minute_file(stage/'grasshoppers-minute.csv',{'station_kw':station})
        verify_minute_file(stage/'public-ev-minute.csv',ev)
        report=dict(configuration='Grasshoppers and public lot, fixed UTC-08:00, version 1',
            intervals=N,annual_clock_years=[2015,2016,2017],fixed_offset_hours=-8,code_sha256=sha(Path(__file__)),
            local_store_open='05:00–23:00 daily; refrigeration stays on its historical elapsed-time sequence',
            public_sessions='Recovered complete original sessions; fixed wall-time starts, same port, FIFO charge conflicts; donor parking tails limited by following reservation.',
            external_worker='Independent anonymous shift opportunity on a seeded 50% of staffed days. One stall from 06:30 to 14:30, energy/duration from a non-anomalous SFU-EVP template; admit only if whole stay fits.',worker_seed=WORKER_SEED,
            grasshoppers=store,public_ev=parking,readback='Both full minute axes, all EV channels and station total compared with formatted exports.',
            outputs={f.name:sha(f) for f in sorted(stage.iterdir())})
        (stage/'grasshoppers-public-ev-validation.json').write_text(json.dumps(report,indent=2)+'\n')
        for f in stage.iterdir():
            f.replace(out/f.name)
        print(json.dumps(dict(annual_store=store['annual'],annual_lot=parking['annual'],workers=parking['accepted_worker_visits']),indent=2))


if __name__=='__main__':
    main()
