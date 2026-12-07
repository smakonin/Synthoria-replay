"""Independently rebuild household water requests from exported event ledgers.

This checker does not import township_water or its helpers. Availability is
checked against the existing production-routine oracle; this is not an
independent validation of that routine model or real household behaviour.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[2]
RUN=ROOT/'.private/township-utilities-run'
HOMES=[f'SYN-H{i:02}' for i in range(1,57)]
N=1096*1440
LOCAL=timezone(timedelta(hours=-8))
ORIGIN=datetime(2015,1,1,tzinfo=LOCAL)
CODE=ROOT/'Article/pilot/2026-12-04-households'
sys.path.insert(0,str(CODE))
from production_activity import resident_days
from routines import _sleep_window

TARGETS=['cold_L','warm40_L','washer30_L','direct_tank_L']
FIXTURES=['shower_L','toilet_L','bathroom_tap_L','kitchen_tap_L',
          'washer_L','dishwasher_L','bath_L','manual_dishwashing_L']


def sha(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def read(path):
    with path.open() as f:
        reader=csv.DictReader(f)
        assert reader.fieldnames[:2]==['timestamp_utc','datetime_local'],path
        return list(reader)


def stamp_minute(text):
    dt=datetime.fromisoformat(text.replace('Z','+00:00'))
    return (dt-ORIGIN).total_seconds()/60


def continuous(mask,duration):
    size=int(math.ceil(duration-1e-12))
    edges=np.flatnonzero(np.diff(np.r_[False,mask,False].astype(np.int8)))
    return bool(len(edges) and np.max(edges[1::2]-edges[::2])>=size)


def oracle(record,days):
    people,present,awake,_,_=resident_days(record,days,20261204)
    awake_all=np.ones_like(present)
    for j,person in enumerate(people):
        for day in [days[0]-timedelta(days=1),*days]:
            lo,hi=_sleep_window(record,person,day,20261204)
            a=max(0,int((lo.to_pydatetime()-ORIGIN).total_seconds()/60))
            b=min(N,int((hi.to_pydatetime()-ORIGIN).total_seconds()/60))
            awake_all[j,a:b]=False
        if person['group']=='preschool':
            awake_all[j].reshape(1096,1440)[:,780:840]=False
        if person['id']=='SYN-H08-A01':
            week=np.repeat([d.weekday() for d in days],1440)
            minute=np.tile(np.arange(1440),1096)
            selected=((np.isin(week,[1,3])&(minute>=1290))
                      |(np.isin(week,[2,4])&(minute<30))
                      |((week==5)&(minute>=1290)&(minute<1410)))&present[j]
            awake[j]|=selected
            awake_all[j]|=selected
    assert np.array_equal(awake,present&awake_all)
    return people,present,awake,awake_all


def check_home(hid,record,folder,occupancy):
    assert (folder/'run-complete.json').exists(),f'{hid}: generation is unfinished'
    receipt=json.loads((folder/'run-complete.json').read_text())
    water_sha=sha(ROOT/'Article/cross-domain/township_water.py')
    assert receipt['fingerprint']['code']['township_water.py']==water_sha,f'{hid}: obsolete generation code'
    h=record['values'];days=[ORIGIN.date()+timedelta(days=i) for i in range(1096)]
    people,present,awake,awake_all=oracle(record,days)
    pindex={p['id']:i for i,p in enumerate(people)}
    assert np.array_equal(present.sum(axis=0),occupancy)
    meals=json.loads((ROOT/f'.private/native-household-run/H{int(hid[-2:]):02}/{hid}/meals.json').read_text())
    cycles=json.loads((ROOT/f'.private/native-household-run/H{int(hid[-2:]):02}/{hid}/appliances.json').read_text())
    cycles={r['event_id']:r for r in cycles if r['status']=='placed'}
    rows=read(folder/'water-events.csv')
    assert len({r['event_id'] for r in rows})==len(rows)
    known_busy=np.zeros_like(present)
    for m in meals:
        a,b=int(m['start']),int(m['end'])
        if 0<=a<N:
            known_busy[int(m['cook']),a:min(N,b)]=True
            for diner in m['residents']:
                known_busy[diner,b:min(N,b+5)]=True
    for r in rows:
        if r['fixture']=='toilet':
            t=int(float(r['start_minute_from_origin']))
            if 0<=t<N:known_busy[pindex[r['person_id']],t]=True
    physical_busy=np.zeros_like(present)
    bathing_resource=np.zeros(N,dtype=bool)
    keys=TARGETS+FIXTURES
    rebuilt=np.zeros((len(keys),N),dtype=np.float64)
    slot={key:i for i,key in enumerate(keys)}
    showers={};baths={};toilet_counts={};home_toilet_counts={}
    meal_taps={};manual={};cycle_water={};censored=0
    adult_fallbacks=0;deferrals=0;censored_details=[]
    toilet_home_ids=set();handwash_ids=set()
    for r in rows:
        fixture=r['fixture'];start=float(r['start_minute_from_origin'])
        duration=float(r['running_duration_minutes']);activity_duration=float(r['activity_duration_minutes'])
        requested=float(r['requested_volume_L']);claimed=float(r['volume_in_release_L'])
        assert duration>0 and activity_duration>=duration and requested>=0
        assert abs(stamp_minute(r['timestamp_utc'])-start)<2e-8
        assert abs(stamp_minute(r['datetime_local'])-start)<2e-8
        assert datetime.fromisoformat(r['datetime_local']).utcoffset()==timedelta(hours=-8)
        assert abs(stamp_minute(r['end_exclusive_utc'])-(start+activity_duration))<2e-8
        pid=r['person_id'];j=pindex.get(pid)
        a=int(math.floor(start));b=int(math.ceil(start+activity_duration-1e-12))
        profile=[]
        if fixture=='shower':
            assert 4<=duration<=12 and abs(duration-activity_duration)<1e-12
            flow=float(h['Confirmed fixed showerhead flow (L/min)'])
            assert np.isclose(requested,flow*duration,atol=1e-9)
            target='warm40_L'
            profile=[(t,flow*max(0,min(t+1,start+duration)-max(t,start))) for t in range(a,b)]
            assert people[j]['group']!='preschool'
            showers[r['event_id']]=(duration,r)
        elif fixture=='bath':
            assert people[j]['group']=='preschool' and 15<=activity_duration<=25
            assert duration==4 and requested==40 and float(r['supervised_duration_minutes'])==activity_duration
            supervisor=pindex[r['supervisor_id']];assert people[supervisor]['group']=='adult'
            assert awake[[j,supervisor],a:b].all()
            assert not known_busy[[j,supervisor],a:b].any()
            assert not physical_busy[[j,supervisor],a:b].any()
            physical_busy[[j,supervisor],a:b]=True
            target='warm40_L';profile=[(a+t,10.) for t in range(4)]
            baths[r['event_id']]=(activity_duration,r)
        elif fixture=='toilet':
            assert duration==activity_duration==1
            home=r['location']=='home'
            assert bool(present[j,a])==home and awake_all[j,a]
            assert requested==(float(h['Confirmed toilet flush volume (L/flush)']) if home else 0)
            target='cold_L';profile=[(a,requested)]
            if home:toilet_home_ids.add(r['event_id'])
            key=(pid,(ORIGIN+timedelta(minutes=a)).date().isoformat())
            toilet_counts[key]=toilet_counts.get(key,0)+1
            home_toilet_counts[key]=home_toilet_counts.get(key,0)+int(home)
        elif fixture=='bathroom_tap':
            assert requested==2 and duration==.5 and r['event_id'].endswith('-handwash')
            assert start%1==.5 and awake[j,a]
            target='warm40_L';profile=[(a,2.)]
            assert r['activity_id'] not in handwash_ids
            handwash_ids.add(r['activity_id'])
        elif fixture=='kitchen_tap':
            m=meals[int(r['source_index'])]
            assert start==m['start'] and requested==3 and duration==.5 and j==m['cook']
            assert r['activity_id']==f'{hid}-meal-{m["kind"]}-{m["start"]}'
            target='warm40_L';profile=[(a,3.)]
            meal_taps[r['activity_id']]=meal_taps.get(r['activity_id'],0)+1
        elif fixture=='manual_dishwashing':
            m=meals[int(r['source_index'])]
            assert h['Dishwasher']=='No' and m['kind']=='dinner'
            assert r['activity_id']==f'{hid}-meal-dinner-{m["start"]}'
            assert requested==12 and duration==activity_duration==2
            assert start>=m['end']+5 and start-(m['end']+5)<=1440
            fallback=r['performer_fallback']=='True'
            adult_fallbacks+=int(fallback)
            assert (j not in m['residents'] and people[j]['group']=='adult') if fallback else j in m['residents']
            assert awake[j,a:min(b,N)].all() and not known_busy[j,a:min(b,N)].any()
            assert not physical_busy[j,a:min(b,N)].any()
            physical_busy[j,a:min(b,N)]=True
            assert float(r['delay_after_requested_start_minutes'])==start-(m['end']+5)
            assert (r['deferred_to_later_day']=='True')==(a//1440>m['start']//1440)
            deferrals+=int(r['deferred_to_later_day']=='True')
            target='warm40_L';profile=[(a,6.),(a+1,6.)]
            manual[r['activity_id']]=manual.get(r['activity_id'],0)+1
        elif fixture=='washer':
            c=cycles[r['activity_id']];assert c['channel']=='washer'
            cycle_start=c['start_s']/60;cycle_duration=c['reference_wave_seconds']/60
            if r['event_id'].endswith('-wash'):
                assert r['event_id']==r['activity_id']+'-wash'
                expected_start=cycle_start;size=min(3,int(math.ceil(cycle_duration/2)));target='washer30_L'
            else:
                assert r['event_id'].endswith('-rinse')
                assert r['event_id']==r['activity_id']+'-rinse'
                offset=int(math.floor(cycle_duration/2));expected_start=cycle_start+offset
                size=min(3,int(math.ceil(cycle_duration-offset)));target='cold_L'
            assert requested==30 and duration==size and start==expected_start
            profile=[(a+t,30/size) for t in range(size)]
            cycle_water[r['activity_id']]=cycle_water.get(r['activity_id'],0)+requested
        elif fixture=='dishwasher':
            c=cycles[r['activity_id']];assert c['channel']=='dishwasher' and h['Dishwasher']=='Yes'
            fill=int(r['event_id'].rsplit('-',1)[1])-1;D=c['reference_wave_seconds']/60
            assert r['event_id']==r['activity_id']+f'-fill-{fill+1}'
            assert fill in (0,1,2) and start==c['start_s']/60+math.floor(fill*D/3)
            assert requested==5 and duration==1
            target='direct_tank_L';profile=[(a,5.)]
            cycle_water[r['activity_id']]=cycle_water.get(r['activity_id'],0)+requested
        else:raise AssertionError((hid,'Unknown fixture',fixture))
        if fixture in ('shower','bath'):
            assert 0<=a<b<=N and awake[j,a:b].all()
            assert not bathing_resource[a:b].any()
            bathing_resource[a:b]=True
            if fixture=='shower':
                assert not known_busy[j,a:b].any() and not physical_busy[j,a:b].any()
                physical_busy[j,a:b]=True
        assert r['water_category']==target
        in_window=0.
        for minute,volume in profile:
            if 0<=minute<N:
                rebuilt[slot[target],minute]+=volume
                rebuilt[slot[fixture+'_L'],minute]+=volume
                in_window+=volume
        assert np.isclose(claimed,in_window,atol=2e-8), (hid,r['event_id'],claimed,in_window)
        assert (r['boundary_censored']=='True')==(in_window<requested-1e-8)
        censored+=int(in_window<requested-1e-8)
        if in_window<requested-1e-8:
            censored_details.append({'event_id':r['event_id'],'activity_id':r['activity_id'],
                                     'fixture':fixture,'timestamp_utc':r['timestamp_utc'],
                                     'requested_L':requested,'in_release_L':in_window,
                                     'outside_release_L':requested-in_window})
    expected_meals=[m for m in meals if 0<=m['start']<N]
    assert sum(meal_taps.values())==len(expected_meals) and all(x==1 for x in meal_taps.values())
    assert handwash_ids==toilet_home_ids
    expected_dinners=sum(m['kind']=='dinner' for m in expected_meals) if h['Dishwasher']=='No' else 0
    assert sum(manual.values())==expected_dinners and all(x==1 for x in manual.values())
    for eid,c in cycles.items():
        if 0<=c['start_s']/60<N and c['channel']!='dryer':
            assert cycle_water[eid]==(60 if c['channel']=='washer' else 15)
    assert np.max(rebuilt[slot['kitchen_tap_L']]+rebuilt[slot['manual_dishwashing_L']])<=6+1e-10
    max_error=0.
    with np.load(folder/'water-request-minute.npz') as z:
        for key in keys:
            error=float(np.max(np.abs(rebuilt[slot[key]]-z[key])));max_error=max(max_error,error)
            assert error<2e-8,(hid,key,error)
        domestic=rebuilt[:4].sum(axis=0)
        assert np.max(np.abs(domestic-z['domestic_L']))<2e-8
        assert np.max(np.abs(domestic-rebuilt[4:].sum(axis=0)))<2e-8
        H05_parity=None
        if hid=='SYN-H05':
            with np.load(ROOT/'Article/cross-domain/H05/water-request-minute.npz') as old:
                for k in old.files:assert np.array_equal(z[k],old[k],equal_nan=True) if z[k].dtype.kind in 'fbiu' else np.array_equal(z[k],old[k])
            H05_parity=True
    # Trial-to-event linkage verifies no selected shower/bath was shortened,
    # redrawn, silently omitted or duplicated. Eligibility uses the source oracle.
    for kind,events in [('shower',showers),('bath',baths)]:
        path=folder/f'{kind}-trials.csv'
        trials=read(path) if path.exists() else []
        groups={'adult','school_age'} if kind=='shower' else {'preschool'}
        assert len(trials)==sum(p['group'] in groups for p in people)*1096
        seen=set();selected_count=0
        for t in trials:
            pid=t['person_id'];j=pindex[pid];day=date.fromisoformat(t['date_local']);off=(day-days[0]).days*1440
            key=(pid,day);assert key not in seen;seen.add(key)
            duration=float(t['sampled_duration_minutes'])
            expected_chance=(.5 if kind=='bath' else .70 if people[j]['group']=='adult' else .85)
            assert float(t['chance'])==expected_chance
            eligible=(continuous(awake[j,off:off+1440],duration) if kind=='shower' else
                      any(continuous(awake[j,off:off+1440]&awake[a,off:off+1440],duration)
                          for a,p in enumerate(people) if p['group']=='adult'))
            assert (t['eligible']=='True')==eligible
            selected=t['selected']=='True';assert not selected or eligible
            assert (t['placed']=='True')==selected
            eid=f'{pid}-{day}-{kind}'
            if selected:
                selected_count+=1;assert eid in events
                assert abs(events[eid][0]-duration)<1e-12
                if kind=='bath':assert t['supervisor_id']==events[eid][1]['supervisor_id']
            else:assert eid not in events
        assert selected_count==len(events)
    toilet_trials=read(folder/'toilet-trials.csv');assert len(toilet_trials)==len(people)*1096
    for t in toilet_trials:
        key=(t['person_id'],t['date_local']);count=int(t['all_location_visits'])
        assert count in (4,5,6) and toilet_counts.get(key,0)==count
        assert home_toilet_counts.get(key,0)==int(t['at_home_visits'])
    return {'home_id':hid,'minute_rows':N,'event_rows':len(rows),'domestic_L':float(domestic.sum()),
            'showers':len(showers),'baths':len(baths),'manual_dishwashing_events':sum(manual.values()),
            'manual_dishwashing_adult_non_diner_fallbacks':adult_fallbacks,
            'manual_dishwashing_cross_day_deferrals':deferrals,
            'censored_events':censored,'maximum_pointwise_rebuild_error_L':max_error,
            'censored_event_details':censored_details,
            'H05_existing_arrays_bit_identical':H05_parity,
            'ledger_sha256':sha(folder/'water-events.csv'),'request_npz_sha256':sha(folder/'water-request-minute.npz'),
            'checks':{'all_fixture_and_target_minute_values_rebuilt':True,'all_event_volumes_and_clocks':True,
                      'source_cycle_and_meal_links':True,'all_selected_trial_durations_retained':True,
                      'source_oracle_home_awake_feasibility':True,'bath_supervision_and_shared_resource':True,
                      'personal_and_kitchen_resource_conflicts':True,'toilet_trial_counts_and_locations':True}}


def run(run_root=RUN,homes=HOMES,output=None):
    run_root=Path(run_root);cache=run_root/'input-cache'
    records=json.loads((cache/'records.json').read_text())
    occupancy=np.load(cache/'occupancy.npy',mmap_mode='r')
    results=[]
    for hid in homes:
        result=check_home(hid,records[hid],run_root/'homes'/hid,occupancy[:,int(hid[-2:])-1])
        results.append(result)
        print(json.dumps({k:result[k] for k in ['home_id','event_rows','maximum_pointwise_rebuild_error_L']}),flush=True)
    report={'scope':'Independent ledger-to-minute water reconstruction; source-routine oracle for feasibility',
            'home_count':len(results),'minute_intervals_per_home':N,'home_minute_records':len(results)*N,
            'home_ids':homes,'homes':results,'all_pass':True,
            'totals':{k:sum(r[k] for r in results) for k in ['event_rows','domestic_L','showers','baths',
                      'manual_dishwashing_events','manual_dishwashing_adult_non_diner_fallbacks',
                      'manual_dishwashing_cross_day_deferrals','censored_events']},
            'method':'No imports from township_water or its helper functions. Fixture profiles are rebuilt from event timestamps, declared physical fixture rules and original appliance/meal records, then compared pointwise to every target and fixture array.',
            'limits':['Resident presence/sleep use the existing production-routine oracle, including H08 awake override. This verifies exported activity feasibility but does not independently validate the routine model.',
                      'This checker validates domestic requests; irrigation allocation, tank mixing, gas generation and serialized wide release CSVs are checked separately.'],
            'checker_sha256':sha(Path(__file__)),'frozen_records_sha256':sha(cache/'records.json')}
    target=Path(output) if output else ROOT/'final_dataset/household-water-independent-validation.json'
    target.parent.mkdir(parents=True,exist_ok=True);target.write_text(json.dumps(report,indent=2)+'\n')
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-root',type=Path,default=RUN)
    parser.add_argument('--homes',nargs='*')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args();run(args.run_root,args.homes or HOMES,args.output)
