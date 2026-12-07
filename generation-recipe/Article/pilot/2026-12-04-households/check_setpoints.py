"""Post-hoc comfort diagnostic; does not alter confirmed capacities/controls."""
from pathlib import Path
from datetime import timezone,timedelta
import json
import pandas as pd
ROOT=Path(__file__).resolve().parent
rows=[]
for run in json.loads((ROOT/'household-run-summary.json').read_text())['runs']:
    if (run['family'],run['mode'],run['clock'],run['other_heat_fraction'],run['wind_policy'])!=('whole_cycle','guide_free','end_label',.5,'wind'):continue
    frame=pd.read_csv(ROOT/'runs'/run['run_id']/'thermal-minute.csv',usecols=['indoor_C','heating_setpoint_C','occupancy_state','seasonal_mode']).iloc[:10080]
    mask=(frame.occupancy_state=='awake')&(frame.seasonal_mode=='heating')
    rows.append(dict(timestamp_utc=pd.Timestamp(run['start']).strftime('%Y-%m-%dT%H:%M:%SZ'),
        datetime_local=pd.Timestamp(run['start']).tz_convert(timezone(timedelta(hours=-8))).strftime('%Y-%m-%d %H:%M:%S-08:00'),
        home_id=run['home_id'],season=run['season'],seed=run['seed'],
        occupied_awake_heating_minutes=int(mask.sum()),minutes_below_heat_setpoint_by_more_than_1C=int((mask&(frame.indoor_C<frame.heating_setpoint_C-1)).sum()),
        minimum_indoor_C=float(frame.indoor_C.min()),maximum_indoor_C=float(frame.indoor_C.max())))
pd.DataFrame(rows).to_csv(ROOT/'thermal-setpoint-diagnostics.csv',index=False)
