"""Generate continuous one-minute whole-home meters and component channels.

Run from local 2015-01-01; --days selects a prefix, --output a new directory.
The power subtotal excludes HVAC, PV and stationary storage.
"""
import argparse
import hashlib
from datetime import date, timedelta
from pathlib import Path
import json
import os
import tempfile

import numpy as np
import pandas as pd
from openpyxl import load_workbook

from appliance_schedule import render
from production_cycles import plan_cycles
from production_activity import resident_days, meal_schedule, light_and_devices
from production_travel import render_ev
from refrigeration.refrigeration import refrigeration
from routines import LOCAL, _groups, CALENDAR
from run_household_pilot import banks

HERE=Path(__file__).resolve().parent
RELEASE=HERE.parents[2]/'final_dataset'
START=date(2015,1,1)
SEED=20261204


def records(book,sheet,header):
    ws=book[sheet]
    ws.reset_dimensions()
    rows=iter(ws.values)
    for _ in range(header):keys=next(rows)
    return [dict(values={k:v for k,v in zip(keys,row) if k}) for row in rows]


def inputs():
    book=load_workbook(RELEASE/'Synthoria Home Inputs.xlsx',read_only=True,data_only=True)
    homes=records(book,'Home Inputs',7)
    donor_ev={r['values']['HUE home']:r['values'].get('EV battery (kWh)') for r in records(book,'HUE Reference',7) if isinstance(r['values'].get('HUE home'),int)}
    adults=records(book,'Adult Occupations',12)
    school=records(book,'School Occupancy',11)
    # The archived schedule helper uses the approved school calendar. Detect
    # subsequent workbook changes before running with an obsolete calendar.
    calendar=records(book,'School Calendar',11)
    current=[(x['First date'].date().isoformat(),x['Last date'].date().isoformat(),x['Weekday classification'])
             for r in calendar for x in [r['values']] if hasattr(x.get('First date'),'date')
             and x['First date'].year in (2015,2016,2017)]
    frozen=[(r['values']['First date'][:10],r['values']['Last date'][:10],r['values']['Weekday classification']) for r in CALENDAR]
    if current!=frozen:raise ValueError('School calendar differs from the generator input')
    book.close()
    result={}
    for rec in homes:
        hid=rec['values'].get('Synthoria home ID')
        if not str(hid).startswith('SYN-H'):continue
        rec['adult_records']=[r for r in adults if r['values'].get('Home ID')==hid]
        rec['school_record']=next((r for r in school if r['values'].get('Synthoria home ID')==hid),None)
        # The source lists only groups away. Explicitly represent children
        # staying home so the frozen pilot's group parser can account for them.
        school_row=rec['school_record']
        if school_row:
            for field in ('Early dismissal weekday','School closure weekday','Summer weekday'):
                value=school_row['values'][field] or ''
                missing=rec['values']['Children']-sum(g['children'] for g in _groups(value))
                if missing>0:school_row['values'][field]=value+f'\n{missing}C All home'
        if len(rec['adult_records'])!=rec['values']['Adults']:raise ValueError(hid)
        rec['source_ev_kwh']=donor_ev[rec['values']['HUE home']]
        result[hid]=rec
    if len(result)!=56:raise ValueError('Expected 56 homes')
    return result


def calibrate(hue):
    """48-cell warm-day hourly energy proxy; no use of 2017 outcomes."""
    weather=pd.read_csv(HERE/'weather/yvr-hourly-2015-2017.csv')
    t=pd.DatetimeIndex(pd.to_datetime(weather.timestamp_utc,utc=True)).tz_convert(LOCAL).tz_localize(None)
    observed=pd.Series(weather.temperature_observed_c.to_numpy(),index=t)
    daily=observed.groupby(t.normalize()).agg(['mean','count'])
    warm=daily.index[(daily['mean']>=18)&(daily['count']==24)&(daily.index.year<2017)]
    warm_by_region={'YVR':warm}
    victoria=pd.read_csv(hue/'Weather_WYJ.csv')
    stamp=pd.to_datetime(victoria.date)+pd.to_timedelta(victoria.hour-1,unit='h')
    observed=pd.Series(pd.to_numeric(victoria.temperature,errors='coerce').to_numpy(),index=stamp)
    observed=observed[~observed.index.duplicated(keep=False)]
    daily=observed.groupby(observed.index.normalize()).agg(['mean','count'])
    warm_by_region['WYJ']=daily.index[(daily['mean']>=18)&(daily['count']==24)&daily.index.year.isin([2015,2016])]
    book=load_workbook(RELEASE/'Synthoria Home Inputs.xlsx',read_only=True,data_only=True)
    metadata={r['values']['HUE home']:r['values'] for r in records(book,'HUE Reference',7)
              if isinstance(r['values'].get('HUE home'),int)}
    book.close()
    models={};sizes={}
    for donor in range(1,29):
        raw=pd.read_csv(hue/f'Residential_{donor}.csv')
        stamp=pd.to_datetime(raw.date)+pd.to_timedelta(raw.hour-1,unit='h')
        energy=pd.to_numeric(raw.energy_kWh,errors='coerce')
        warm=warm_by_region[metadata[donor]['Weather region'] or 'YVR']
        use=~stamp.duplicated(keep=False)&stamp.dt.normalize().isin(warm)&energy.ge(0)&np.isfinite(energy)
        label=stamp[use].dt.hour+24*(stamp[use].dt.dayofweek>=5)
        y=energy[use]
        sizes[donor]=len(y)
        if len(y):
            means=[]
            for slot in range(48):
                sub=y[label==slot];pool=y[label%24==slot%24]
                prior=pool.mean() if len(pool) else y.mean()
                means.append((sub.sum()+max(0,8-len(sub))*prior)/max(8,len(sub))*1000)
            models[donor]=np.array(means)
    if not models:raise ValueError('No eligible warm-day calibration hours')
    profiles=dict(models)
    for donor in sizes:
        if donor not in models:
            peers=[profile for k,profile in models.items()
                   if metadata[k]['Dwelling type']==metadata[donor]['Dwelling type']]
            profiles[donor]=np.median(peers or list(models.values()),axis=0)
    return profiles,sizes


def explicit_loads(rec,fixtures,days,seed,bank,controls=None):
    home=rec['values'];hid=home['Synthoria home ID']
    # A full extra week allows an appliance started in the requested period
    # to finish across midnight, week boundaries or the end of the request.
    start=pd.Timestamp(days[0],tz=LOCAL).tz_convert('UTC')
    times=pd.date_range(start,periods=len(days)*1440,freq='min')
    people,present,awake,work,trips=resident_days(rec,days,seed)
    for j,p in enumerate(people):
        if p['id']=='SYN-H08-A01':
            local=times.tz_convert(LOCAL);d=local.dayofweek.to_numpy()
            m=local.hour.to_numpy()*60+local.minute.to_numpy()
            special=(np.isin(d,[1,3])&(m>=1290))|(np.isin(d,[2,4])&(m<30))|((d==5)&(m>=1290)&(m<1410))
            awake[j]|=special&present[j]
    meals=meal_schedule(hid,days,awake,seed)
    adults=[j for j,p in enumerate(people) if p['group']=='adult']
    adult_awake=awake[adults].any(axis=0)
    dinners={}
    for e in meals:
        if e['kind']=='dinner':
            i=e['start']//1440
            dinners[days[i]]=min(dinners.get(days[i],1440),e['end']-1440*i)
    proposals=plan_cycles(home,days,adult_awake,seed,bank,dinners)
    failed=[r for r in proposals if r['status']!='placed' and r['channel']!='dishwasher']
    if failed:raise ValueError(f'{hid} unplaced cycle: {failed[0]}')
    native=render(proposals,bank,times,'guide_free')
    if native['curtailed_intervals']:raise ValueError(f'{hid}: native HLST curtailed cycles')
    app=native['power_W']
    for j,name in enumerate(('washer','dryer','dishwasher')):
        expected=sum(bank[name][r['source_index']].sum(dtype=float)/60 for r in proposals if r['channel']==name and r['status']=='placed')
        if not np.isclose(app[:,j].sum(),expected):raise ValueError(f'{hid} {name} lost energy')
    # Refrigeration has no post-2017 release timeline.
    valid=times<pd.Timestamp('2018-01-01',tz=LOCAL)
    cold=refrigeration(home,times[valid],seed)
    light,out,electronics,station=light_and_devices(home,fixtures,times,people,present,awake,work,trips,meals,seed,controls)
    electric=home['Cooking fuel']=='Electricity'
    cooking=np.zeros(len(times))
    for e in meals:
        if e['range_on']:cooking[e['start']:e['end']]=2000 if electric else 3000
    n=(len(days)-7)*1440
    ev,trips,sessions=render_ev(home,times[:n],[t for t in trips if t['start']<n])
    frame=pd.DataFrame({key:value[:n] for key,value in dict(**cold,
        washer_W=app[:,0],dryer_W=app[:,1],dishwasher_W=app[:,2],indoor_lighting_W=light,
        outdoor_lighting_W=out,electronics_W=electronics,extra_workstation_W=station,
        electric_range_W=cooking*electric,gas_range_input_W=cooking*(not electric),private_ev_W=ev).items()})
    return frame,awake[:,:n].sum(axis=0),times[:n],proposals,meals,trips,sessions


def simulate(args):
    homes=inputs()
    fixtures=pd.read_csv(RELEASE/'household-lighting-fixtures.csv')
    proxies,samples=calibrate(args.hue)
    bank=banks()['whole_cycle']
    baseline={}
    ids=list(homes)
    if args.home:
        ids=[hid for hid in ids if hid in args.home]
    reports=[]
    for hid in ids:
        rec=homes[hid];h=rec['values'];donor=h['HUE home']
        fx=fixtures.loc[fixtures.home_id==hid].to_dict('records')
        if not fx:raise ValueError(f'No fixture inventory for {hid}')
        if donor not in baseline:
            # Fixed summer fortnight, independent of requested production horizon.
            refdays=[date(2015,7,6)+timedelta(days=i) for i in range(21)]
            base_id=f'SYN-H{donor:02d}'
            base=homes[base_id]
            base_fx=fixtures.loc[fixtures.home_id==base_id].to_dict('records')
            ref,aw,_,_,_,_,_=explicit_loads(base,base_fx,refdays,args.seed,bank)
            exclude=['gas_range_input_W']
            if not base['source_ev_kwh']:
                exclude.append('private_ev_W')
            draws=ref.drop(columns=exclude).sum(axis=1)
            pop=base['values']['Adults']+base['values']['Children']
            baseline[donor]=(draws.mean(),np.mean(.7+.3*aw/pop),pop)
        days=[START+timedelta(days=i) for i in range(args.days+7)]
        controls={}
        f,awake,times,cycles,meals,trips,sessions=explicit_loads(rec,fx,days,args.seed,bank,controls)
        watts,norm,base_pop=baseline[donor];pop=h['Adults']+h['Children']
        local=times.tz_convert(LOCAL)
        slot=local.hour.to_numpy()+24*(local.dayofweek.to_numpy()>=5)
        f['other_plug_W']=np.maximum(0,proxies[donor][slot]-watts)*np.sqrt(pop/base_pop)*(.7+.3*awake/pop)/norm
        f['appliance_plug_ev_subtotal_W']=f.drop(columns='gas_range_input_W').sum(axis=1)
        conditioned='basement' in str(h['Other appliance details']).split('Pilot indoor lighting')[0].lower()
        f['indoor_sensible_gain_W']=(f.fridge_W+f.freezer_W*conditioned+f.indoor_lighting_W+
            f.electronics_W+f.extra_workstation_W+.4*(f.electric_range_W+f.gas_range_input_W)+
            .8*f.washer_W+.15*f.dryer_W+.6*f.dishwasher_W+.5*f.other_plug_W)
        if not np.isfinite(f).all().all() or f.min().min() < -1e-7:raise ValueError(hid)
        if f.private_ev_W.max()>1000*(h['Home charging (kW)'] or 0)+1e-6:raise ValueError('EV exceeds charger')
        from production_meter import whole_home
        f=pd.concat([f,whole_home(h,times,awake,controls,f,args.seed)],axis=1)
        n=len(f)
        directory=args.output/hid;directory.mkdir()
        f.insert(0,'datetime_local',local);f.insert(0,'timestamp_utc',times)
        f.to_csv(directory/'minute.csv',index=False,float_format='%.6f')
        for name,events,key in [('appliances',cycles,'start_s'),('meals',meals,'start'),('trips',trips,'start'),('charging',sessions,'start')]:
            filtered=[e for e in events if e[key] is None or e[key]<(n*60 if key=='start_s' else n)]
            (directory/(name+'.json')).write_text(json.dumps(filtered,indent=2,default=float))
        reports.append(dict(home=hid,minutes=n,donor=donor,calibration_hours=samples[donor],
                            explicit_reference_W=watts,subtotal_kWh=f.appliance_plug_ev_subtotal_W.sum()/60000,
                            ev_kWh=f.private_ev_W.sum()/60000))
        print(hid,flush=True)
    pd.DataFrame(reports).to_csv(args.output/'summary.csv',index=False)
    from production_weather import PRECIP, weather
    pd.DataFrame(weather(args.days,args.seed)[-1]).to_csv(args.output/'precipitation-timing.csv',index=False)
    dependencies = [RELEASE/'pv-initial-snow-cover-2015.csv', HERE/'household_thermal.py',
                    HERE/'weather/castlegar-hourly-2015-2017.csv', HERE/'weather/castlegar-wind-hourly.csv',
                    *sorted(PRECIP.glob('storm-days-*.csv')), *[PRECIP/name for name in ('approved-daily-precipitation.csv','gauge-interval-phase-audit.csv','hourly-observations.csv.gz','airport-reports.csv.gz')],RELEASE/'Synthoria Home Inputs.xlsx', RELEASE/'household-lighting-fixtures.csv',
                    HERE/'inputs/whole_cycle.npz', HERE/'weather/yvr-hourly-2015-2017.csv',
                    HERE/'inputs-audit-households.json', HERE/'ev/official-dataset-metadata.json',
                    args.hue/'Weather_WYJ.csv', *sorted(args.hue.glob('Residential_*.csv')),
                    *sorted((HERE/'refrigeration').glob('*cycles.npz')), HERE/'refrigeration/parameters.json',
                    HERE/'refrigeration/refrigeration.py', HERE/'code/synth_gen_tool/cycle_bank.py',
                    HERE/'run_household_pilot.py', HERE/'composite_inputs.py', HERE/'appliance_schedule.py', HERE/'code/synth_gen_tool/household.py', HERE/'code/synth_gen_tool/events.py',
                    HERE/'routines.py', Path(__file__), *sorted(HERE.glob('production_*.py'))]
    from production_travel import CAPTURES
    dependencies.extend(HERE/'ev'/name for _,name in CAPTURES.values())
    hashes={str(path.resolve()):hashlib.sha256(path.read_bytes()).hexdigest() for path in dependencies}
    (args.output/'manifest.json').write_text(json.dumps(dict(seed=args.seed, local_start=str(START),
        days=args.days, homes=ids, sha256=hashes, numpy=np.__version__, pandas=pd.__version__),
        indent=2)+'\n')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--days',type=int,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--hue',type=Path,default=Path('/Volumes/ai/datasets/HUE'))
    parser.add_argument('--seed',type=int,default=SEED)
    parser.add_argument('--home',action='append',choices=[f'SYN-H{i:02}' for i in range(1,57)])
    args=parser.parse_args()
    if not 1<=args.days<=1096:parser.error('--days must be between 1 and 1096')
    if args.output.exists():parser.error('output directory already exists')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    dest=args.output
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        args.output=Path(tmp)/'results';args.output.mkdir()
        simulate(args)
        os.rename(args.output,dest)
