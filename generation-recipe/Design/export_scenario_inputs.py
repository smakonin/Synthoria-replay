"""Rebuild release scenario inputs from frozen production records and dated registers."""
import csv
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / 'final_dataset'
OUT = RELEASE / 'scenario-inputs'
PILOT = ROOT / 'Article/pilot/2026-12-04-households'
LOCAL = timezone(timedelta(hours=-8))
sys.path.insert(0, str(PILOT))


def read(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def clock(t):
    return dict(timestamp_utc=t.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                datetime_local=t.astimezone(LOCAL).isoformat(sep=' '))


def write(name, rows):
    with (OUT / name).open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def pairs(records_path=None):
    if records_path is None:
        current=ROOT/'.private/stratified-utilities-run/input-cache/records.json'
        records_path=current if current.exists() else ROOT/'.private/township-utilities-run/input-cache/records.json'
    frozen = json.loads(Path(records_path).read_text())
    placement = {r['home_id']:r for r in read(RELEASE/'Synthoria Home Placement.csv')}
    run = json.loads((RELEASE/'household-electricity/generation-manifest.json').read_text())
    assert len(placement) == 56 and placement.keys() == frozen.keys()
    blank = dict(timestamp_utc='', datetime_local='')
    configs, comparisons = [], []
    def fields(home):
        record = frozen[home]
        groups = {'home':record['values'], 'placement':placement[home],
                  'school':(record['school_record'] or {}).get('values', {}),
                  'source':{'source_ev_kwh':record['source_ev_kwh']}}
        for adult in record['adult_records']:
            values = adult['values']
            groups[values['Adult ID'].split('-')[-1]] = values
        return {(group, key):value for group, values in groups.items() for key,value in values.items()}
    for home,p in placement.items():
        base = p['baseline_home_id']
        configs.append(dict(**blank, home_id=home, baseline_home_id=base, source_hue_home=p['source_hue_home'],
                            run_seed=run['seed'], home_random_stream_key=home,
                            hlst_revision=run['tracegan2_hlst_revision'], bank=run['bank'], renderer=run['nativerender']))
        if home == base:
            continue
        assert placement[base]['source_hue_home'] == p['source_hue_home']
        left, right = fields(base), fields(home)
        for k in sorted(left.keys() | right.keys()):
            a,b = left.get(k), right.get(k)
            status = ('variant_only' if k not in left else 'baseline_only' if k not in right else
                      'unspecified' if a is None and b is None else 'shared' if a == b else 'changed')
            comparisons.append(dict(**blank,baseline_home_id=base,variant_home_id=home,group=k[0],field=k[1],
                                    baseline_json=json.dumps(a) if k in left else '',
                                    variant_json=json.dumps(b) if k in right else '',comparison=status))
    assert len({r['baseline_home_id'] for r in comparisons}) == len({r['variant_home_id'] for r in comparisons}) == 28
    write('home-run-configurations.csv', configs)
    write('donor-pair-fields.csv', comparisons)


def calendar():
    from routines import CALENDAR, day_class
    rows = []
    for i,r in enumerate(read(RELEASE/'operating-calendar.csv')):
        t = datetime.fromisoformat(r['local_date']).replace(tzinfo=LOCAL)
        assert t.date() == (datetime(2015,1,1)+timedelta(days=i)).date()
        entries = [item['values'] for item in CALENDAR if item['values']['First date'][:10]<=r['local_date']<=item['values']['Last date'][:10]]
        staffed = r['staffed_workday'] == '1'
        rows.append(dict(**clock(t), **r, weekday=t.strftime('%A'), household_day_class=day_class(t.date()),
                         calendar_occasion=' | '.join(str(e['Occasion']) for e in entries),
                         school_calendar_class=' | '.join(e['Weekday classification'] for e in entries),
                         mill_primary='06:30-14:30' if staffed else '', mill_evening='15:00-22:30' if staffed else '',
                         kiln_available_24h=1, station_open='05:00-23:00'))
    assert len(rows) == 1096
    write('township-calendar.csv',rows)


def weather():
    import numpy as np
    import pandas as pd
    from production_weather import weather as effective_weather
    from production_sky import sunlight_and_cloud
    folder = PILOT/'weather'
    temp, wind = [pd.read_csv(folder/p) for p in ('castlegar-hourly-2015-2017.csv','castlegar-wind-hourly.csv')]
    assert temp.timestamp_utc.equals(wind.timestamp_utc) and temp.datetime_local.equals(wind.datetime_local)
    grid = pd.date_range('2015-01-01T08:00Z',periods=26304,freq='h')
    assert pd.DatetimeIndex(pd.to_datetime(temp.timestamp_utc,utc=True)).equals(grid)
    hourly = temp.iloc[:,:8].rename(columns={'temperature':'temperature_c'}).copy()
    for k in ['wind_speed_mps','wind_speed_observed_mps','wind_is_imputed','wind_method','wind_donor_timestamp_utc']:
        hourly[k] = wind[k]
    hourly.to_csv(OUT/'weather-hourly.csv',index=False)
    days = read(ROOT/'.private/precipitation-coverage/approved-daily-precipitation.csv')
    assert len(days)==1096
    write('precipitation-daily.csv',[dict(**clock(datetime.fromisoformat(r['date_label']).replace(hour=8,tzinfo=LOCAL)),**r) for r in days])
    seed = json.loads((RELEASE/'household-electricity/generation-manifest.json').read_text())['seed']
    t,w,wet,dry,snow,_ = effective_weather(1096,seed)
    minutes = pd.date_range(grid[0], periods=1578240, freq='min')
    sun,cloud = sunlight_and_cloud(minutes,seed)
    assert np.array_equal(t,np.repeat(hourly.temperature_c,60)) and not (wet & dry).any()
    assert all(np.isfinite(v).all() for v in (w,sun,cloud)) and np.nanmin(snow)>=0
    frame = pd.DataFrame(dict(timestamp_utc=minutes.strftime('%Y-%m-%dT%H:%M:%SZ'),
                              datetime_local=minutes.tz_convert(LOCAL).strftime('%Y-%m-%d %H:%M:%S-08:00'),
                              temperature_c=t,prior_10min_wind_mps=w,precipitation_state=np.select([wet,dry],['wet','dry'],default='unknown'),
                              snowfall_cm_per_min=snow,sunlight_index=sun,cloud_transmission=cloud))
    frame.to_csv(OUT/'weather-minute.csv',index=False,float_format='%.12g')


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tasks',nargs='*',choices=['pairs','calendar','weather'])
    parser.add_argument('--records',type=Path,help='Current household metadata for pair comparisons; electrical generation provenance remains in its original manifest')
    args=parser.parse_args()
    OUT.mkdir(exist_ok=True)
    for task in args.tasks or ['pairs','calendar','weather']:
        {'pairs':lambda:pairs(args.records),'calendar':calendar,'weather':weather}[task]()
