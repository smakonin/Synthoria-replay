"""Create separate one-minute station and lot meter scenarios. Run with pandas and numpy."""
from pathlib import Path
import json
import numpy as np
import pandas as pd

root = Path(__file__).resolve().parent
out = root / 'Generated'
out.mkdir(exist_ok=True)
rng = np.random.default_rng(201517)
utc = pd.date_range('2015-01-01 08:00', '2018-01-01 08:00', freq='min', inclusive='left', tz='UTC')
local = utc.tz_convert('America/Vancouver')
assert len(utc) == 1578240 and np.all(np.diff(utc.asi8) == utc.asi8[1]-utc.asi8[0])
pieces = [pd.read_csv(p, usecols=[0,1,2,3,4], index_col=0) for p in sorted((root/'SolarPlus-Optimizer-main/historical-data').glob('*.csv'))]
meters = pd.concat(pieces).sort_index() / 1000
source = meters.building
source.index = pd.to_datetime(source.index, utc=True)
assert source.index.is_unique and (source.index == source.index.floor('min')).all()
source = source.reindex(pd.date_range(source.index.min(), source.index.max(), freq='min'))
source.rename('building_kw').to_csv(out/'blue-lake-native-minutes.csv.gz',index_label='utc', na_rep='')
# Require a positive main meter on at least 75% of the ordinary donor day.
# Refrigeration uses the three named measured channels together.
meters.index = pd.to_datetime(meters.index,utc=True).tz_convert('America/Los_Angeles')
cold = meters[['freezer','ref_comp','ref_fan']].sum(axis=1,min_count=3)
cold = cold.where(cold > 0)
clock_minute = meters.index.hour*60+meters.index.minute
cold_template = cold.groupby(clock_minute).median().reindex(range(1440)).interpolate(limit_direction='both')
assert cold_template.notna().all() and cold_template.min()>0
donors = {}
for day, frame in meters.groupby(meters.index.date):
    if len(frame)!=1440 or (frame.index[-1]-frame.index[0]).total_seconds()!=86340:
        continue
    main = frame.building.where(frame.building>0)
    if main.notna().mean()<.75:
        continue
    donors[day] = main.interpolate(limit_direction='both').to_numpy()
assert donors
station = np.empty(len(utc)); daymap=[]
for day, rows in pd.Series(np.arange(len(utc)),index=local).groupby(local.date):
    def score(d):
        m=abs(d.month-day.month)
        return (int((d.weekday()<5)!=(day.weekday()<5)),min(m,12-m))
    best=min(map(score,donors))
    candidates=[d for d in donors if score(d)==best]
    donor=candidates[rng.integers(len(candidates))]
    minutes = rows.index.hour*60+rows.index.minute
    refrigeration = cold_template.to_numpy()[minutes]
    opened = (minutes>=300)&(minutes<1380)
    station[rows.values] = np.where(opened,np.maximum(donors[donor][minutes],refrigeration),refrigeration)
    daymap.append((day,donor))
pd.DataFrame(daymap,columns=['target_local_date','source_local_date']).to_csv(out/'station-donor-days.csv',index=False)
pd.DataFrame({'utc':utc,'station_kw':station}).to_csv(out/'grasshoppers-minute.csv.gz',index=False,float_format='%.8f')
assert np.isfinite(station).all() and station.min()>0
closed = (local.hour < 5) | (local.hour >= 23)
assert np.allclose(station[closed],cold_template.to_numpy()[(local.hour*60+local.minute)[closed]])
# Pin the previously released EV stream independently of station donor selection.
rng.bit_generator.state = {'bit_generator': 'PCG64', 'state': {'state': 81307398466086148766158787035341643438, 'inc': 168836472621137471080527522269692078541}, 'has_uint32': 0, 'uinteger': 3251509191}
# Empirical constant-rate templates from bounded Level 2 sessions.
data=Path('/Volumes/ai/datasets/SFU-EVP/R2')
sessions=pd.read_csv(data/'Sessions.csv',usecols=['station_id','port_no','energy','total_charging_duration','start_ts','end_ts'])
ports=pd.read_csv(data/'Stations.csv',usecols=['station_id','port_no','level'])
sessions=sessions.merge(ports[ports.level=='L2'][['station_id','port_no']].drop_duplicates())
duration=pd.to_timedelta(sessions.total_charging_duration,errors='coerce').dt.total_seconds()
sessions=sessions.assign(minutes=np.ceil(duration/60),kw=60*sessions.energy/np.ceil(duration/60))
templates=sessions[(duration>0)&(duration<=sessions.end_ts-sessions.start_ts)&(sessions.minutes<=360)&(sessions.kw>0)&(sessions.kw<=6.6)]
mins=templates.minutes.to_numpy(int); rates=templates.kw.to_numpy()
power=np.zeros((len(utc),4)); clock=local.hour.to_numpy()
# Sample starts with afternoon/evening preference. Reject overlaps; keep complete templates.
weights=np.select([(clock>=15)&(clock<22),(clock>=12)&(clock<15),(clock>=22)], [1,.2,.14], default=.025)
weights/=weights.sum()
for port,target in enumerate([.4,.35,.35,.1]):
    remaining=round(target*len(utc)); col=power[:,port]
    while remaining:
        for start in rng.choice(len(utc),size=5000,p=weights):
            eligible=np.flatnonzero(mins<=remaining) if remaining<360 else None
            k=rng.choice(eligible) if eligible is not None else rng.integers(len(mins))
            end=start+mins[k]
            if end<=len(col) and not col[start:end].any():
                col[start:end]=rates[k]; remaining-=mins[k]
                if not remaining:break
ev=pd.DataFrame(power,columns=['port_1_kw','port_2_kw','port_3_kw','port_4_kw'])
ev['lot_kw']=power.sum(axis=1);ev.insert(0,'utc',utc)
ev.to_csv(out/'public-ev-minute.csv.gz',index=False,float_format='%.9f')
util=(power>0).mean(axis=0)
assert np.allclose(util,[.4,.35,.35,.1]) and np.isfinite(station).all()
report=dict(minutes=len(utc),source_grid_minutes=len(source),source_observations=int(source.count()),eligible_donor_days=len(donors),eligible_templates=len(mins),port_utilization=util.tolist(),lot_utilization=float(util.mean()),occupancy_by_local_window={label:float((power[mask]>0).mean()) for label,mask in [('06-12',(clock>=6)&(clock<12)),('12-15',(clock>=12)&(clock<15)),('15-22',(clock>=15)&(clock<22)),('22-06',(clock>=22)|(clock<6))]})
(out/'validation.json').write_text(json.dumps(report,indent=2))
