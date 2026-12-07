"""Generate household gas fuel and continuous storage-water-heater states.

The input native gas-heat channel is useful heat, including fireplaces. It is
split using the recorded furnace/boiler auxiliary channels before applying the
explicit per-equipment fuel-conversion assignments. No electricity waveform or
household indoor temperature is regenerated here.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd

from heating_assignments import load as load_assignment
from h05_gas import mix, thermal_run as reference_thermal_run, clock_slice, BTU_IT_TO_KJ, CP

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
N=1096*1440
COEFFICIENTS={'Basic':1.8,'Standard':1.2,'Upgraded':.8}
FLOAT_FIELDS=['tank_start_C','tank_end_C','tank_draw_L','mixed40_tank_L','mixed30_tank_L',
              'delivered40_C','delivered30_C','direct_tank_delivered_C','tank_standby_kJ',
              'tank_draw_heat_kJ','tank_storage_change_kJ','tank_balance_residual_kJ','dhw_gas_GJ']


def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def thermal_run(requests,indoor,inlet,*,capacity_L,rated_BTU_h,recovery_efficiency,ua_W_K):
    """Same minute equation/order as H05 with direct array writes for batch use."""
    n=len(indoor)
    result={k:np.zeros(n) for k in FLOAT_FIELDS}
    for k in ['delivered40_C','delivered30_C','direct_tank_delivered_C']:result[k][:]=np.nan
    result.update(tank_burner_on=np.zeros(n,bool),warm40_target_missed=np.zeros(n,bool),
                  washer30_target_missed=np.zeros(n,bool),tank_draw_over_capacity=np.zeros(n,bool))
    start,end,draw,h40,h30,d40,d30,dd,stand,heat,stored,resid,fuel=[result[k] for k in FLOAT_FIELDS]
    bon,miss40,miss30,over=[result[k] for k in ['tank_burner_on','warm40_target_missed','washer30_target_missed','tank_draw_over_capacity']]
    q40,q30,direct=[requests[k] for k in ['warm40_L','washer30_L','direct_tank_L']]
    current,burner=60.,False
    firing=rated_BTU_h/60*BTU_IT_TO_KJ
    mass_cp=capacity_L*CP
    for i in range(n):
        t=current
        if t<=55:burner=True
        elif t>=60:burner=False
        gas=firing if burner else 0.
        hot40,del40,m40=mix(q40[i],40.,t,inlet[i])
        hot30,del30,m30=mix(q30[i],30.,t,inlet[i])
        volume=hot40+hot30+direct[i]
        excess=volume>capacity_L
        if excess:raise ValueError(f'Tank withdrawal {volume}L exceeds {capacity_L}L at minute{i}')
        standby=ua_W_K*(t-indoor[i])*60/1000
        draw_heat=CP*volume*(t-inlet[i])
        change=recovery_efficiency*gas-standby-draw_heat
        current=t+change/mass_cp
        residual=mass_cp*(current-t)-(recovery_efficiency*gas-standby-draw_heat)
        start[i]=t;end[i]=current;draw[i]=volume;h40[i]=hot40;h30[i]=hot30
        d40[i]=del40;d30[i]=del30;dd[i]=t if direct[i]>0 else np.nan
        stand[i]=standby;heat[i]=draw_heat;stored[i]=mass_cp*(current-t);resid[i]=residual;fuel[i]=gas/1e6
        bon[i]=burner;miss40[i]=m40;miss30[i]=m30;over[i]=excess
    assert np.array_equal(start[1:],end[:-1])
    assert np.max(np.abs(resid))<1e-8
    return result


def split_useful_heat(home_id,h,source,assignment):
    """Recover primary/supplemental appliance boundaries from native operation."""
    total=np.asarray(source['gas_heat_delivered_W'],float)
    aux=np.asarray(source['primary_gas_aux_W'],float)
    pump=np.asarray(source['supplemental_boiler_pump_W'],float)
    assert set(np.unique(aux))<={0.,50.,300.}
    assert set(np.unique(pump))<={0.,50.}
    capacity=48*COEFFICIENTS[h['Insulation / envelope']]*float(h['Floor area (m²)'])
    furnace=capacity*(aux==300)
    boiler=capacity*(aux==50)+.25*capacity*(pump==50)
    fireplace=total-furnace-boiler
    assert fireplace.min()>=-2e-6,(home_id,'negative residual gas heat',fireplace.min())
    fireplace[np.abs(fireplace)<2e-6]=0
    classes={e['end_use_class'] for e in assignment['equipment']}
    if 'furnace' not in classes:assert not furnace.any(),home_id
    if 'boiler' not in classes:assert not boiler.any(),home_id
    if 'fireplace' not in classes:assert not fireplace.any(),(home_id,'unassigned fireplace residual')
    else:
        maximum=sum(e['count'] for e in assignment['equipment'] if e['end_use_class']=='fireplace')
        count=fireplace/(15000*.29307107)
        assert np.max(np.abs(count-np.rint(count)))<1e-8,(home_id,'nonintegral fireplace count')
        assert count.max()<=maximum+1e-8
    assert np.max(np.abs(total-furnace-boiler-fireplace))<2e-6
    return {kind+'_useful_heat_kJ':a*.06 for kind,a in [('boiler',boiler),('furnace',furnace),('fireplace',fireplace)]}


def load_arrays(value):
    if isinstance(value,dict):return value
    with np.load(value) as z:return {k:z[k] for k in z.files}


def write_events(home_id,output,arrays):
    events=[]
    raw=ROOT/f'.private/native-household-run/H{int(home_id[-2:]):02}/{home_id}'
    meals=json.loads((raw/'meals.json').read_text())
    utc,local=clock_slice(0,N+1)
    for j,e in enumerate(meals):
        if not e.get('range_on') or e['start']>=N:continue
        a,b=max(0,e['start']),min(N,e['end'])
        value=float(arrays['cooking_gas_GJ'][a:b].sum())
        if value==0:continue
        activity=f"{home_id}-meal-{e['kind']}-{e['start']}"
        events.append({'timestamp_utc':utc[a],'datetime_local':local[a],
                       'end_utc_exclusive':utc[b],'end_local_exclusive':local[b],
                       'home_id':home_id,'event_id':activity+'-gas-range','activity_id':activity,
                       'end_use':'cooking','fuel_GJ':value,'source_index':j})
    for label,key in [('boiler','boiler_gas_GJ'),('furnace','furnace_gas_GJ'),('fireplace','fireplace_gas_GJ'),('dhw-burner','dhw_gas_GJ')]:
        active=arrays[key]>0;edge=np.diff(np.r_[False,active,False].astype(np.int8))
        for a,b in zip(np.flatnonzero(edge==1),np.flatnonzero(edge==-1)):
            events.append({'timestamp_utc':utc[a],'datetime_local':local[a],
                           'end_utc_exclusive':utc[b],'end_local_exclusive':local[b],
                           'home_id':home_id,'event_id':f'{home_id}-{label}-{a}','activity_id':'',
                           'end_use':label,'fuel_GJ':float(arrays[key][a:b].sum()),'source_index':''})
    frame=pd.DataFrame(events).sort_values(['timestamp_utc','event_id'])
    frame.to_csv(output/'gas-events.csv',index=False,float_format='%.15g')
    for label,key in [('boiler','boiler_gas_GJ'),('furnace','furnace_gas_GJ'),('fireplace','fireplace_gas_GJ'),('dhw-burner','dhw_gas_GJ'),('cooking','cooking_gas_GJ')]:
        assert np.isclose(frame.loc[frame.end_use==label,'fuel_GJ'].sum(),arrays[key].sum(),atol=1e-9)
    return len(frame)


def generate_home(home_id,output,record,source_npz,water_npz,*,assignment_path=None,write_event_ledger=True):
    started=time.monotonic();output=Path(output);output.mkdir(parents=True,exist_ok=True)
    h=record.get('values',record)
    assert h['Synthoria home ID']==home_id
    assignment=load_assignment(home_id,assignment_path) if assignment_path else load_assignment(home_id)
    source,requests=load_arrays(source_npz),load_arrays(water_npz)
    for k in ['indoor_C','inlet_C','gas_heat_delivered_W','gas_range_input_W','primary_gas_aux_W','supplemental_boiler_pump_W']:
        assert source[k].shape==(N,) and np.isfinite(source[k]).all(),(home_id,k)
    for k in ['cold_L','warm40_L','washer30_L','direct_tank_L','domestic_L']:
        assert requests[k].shape==(N,) and np.isfinite(requests[k]).all() and (requests[k]>=0).all(),(home_id,k)
    assert np.allclose(requests['domestic_L'],sum(requests[k] for k in ['cold_L','warm40_L','washer30_L','direct_tank_L']))
    capacity=float(h['Confirmed hot water tank capacity (L)'])
    rate=float(h['Confirmed water heater burner input (BTU/h)'])
    recovery=float(h['Confirmed water heater recovery efficiency'])
    ua=float(h['Confirmed tank standby heat-loss coefficient (W/K)'])
    assert capacity in [100,150,200] and recovery==.78
    assert h['Confirmed water heater burner restart (°C)']==55 and h['Confirmed water heater storage setpoint (°C)']==60
    arrays=thermal_run(requests,source['indoor_C'],source['inlet_C'],capacity_L=capacity,rated_BTU_h=rate,recovery_efficiency=recovery,ua_W_K=ua)
    useful=split_useful_heat(home_id,h,source,assignment)
    arrays.update(useful)
    for kind in ['boiler','furnace','fireplace']:
        eta=assignment['gas_efficiency_HHV'][kind]
        if eta is None:
            assert not useful[kind+'_useful_heat_kJ'].any(),(home_id,'fuel requested for uninstalled equipment',kind)
            arrays[kind+'_gas_GJ']=np.zeros(N)
        else:
            arrays[kind+'_gas_GJ']=useful[kind+'_useful_heat_kJ']/eta/1e6
    arrays['space_heating_gas_GJ']=sum(arrays[k+'_gas_GJ'] for k in ['boiler','furnace','fireplace'])
    arrays['space_heating_useful_heat_kJ']=sum(useful.values())
    arrays['cooking_gas_GJ']=source['gas_range_input_W']*.06/1e6
    if h['Cooking fuel']=='Electricity':assert not arrays['cooking_gas_GJ'].any()
    else:assert h['Cooking fuel']=='Natural gas' and set(np.unique(source['gas_range_input_W']))<={0.,3000.}
    arrays['total_gas_GJ']=arrays['space_heating_gas_GJ']+arrays['dhw_gas_GJ']+arrays['cooking_gas_GJ']
    for k in ['domestic_L','cold_L','warm40_L','washer30_L','direct_tank_L']:arrays[k]=requests[k]
    arrays['indoor_C'],arrays['inlet_C']=source['indoor_C'],source['inlet_C']
    tmp=output/'gas-results.tmp.npz';np.savez_compressed(tmp,**arrays);tmp.replace(output/'gas-results.npz')
    utc,local=clock_slice(0,N)
    sums=['total_gas_GJ','space_heating_gas_GJ','boiler_gas_GJ','furnace_gas_GJ','fireplace_gas_GJ','dhw_gas_GJ','cooking_gas_GJ',
          'space_heating_useful_heat_kJ','boiler_useful_heat_kJ','furnace_useful_heat_kJ','fireplace_useful_heat_kJ',
          'tank_draw_L','tank_standby_kJ','tank_draw_heat_kJ','tank_storage_change_kJ']
    daily={'timestamp_utc':utc[::1440],'datetime_local':local[::1440],'date_local':[str(x)[:10] for x in local[::1440]],'home_id':home_id}
    for k in sums:daily[k]=arrays[k].reshape(1096,1440).sum(axis=1)
    for k in ['warm40_target_missed','washer30_target_missed','tank_draw_over_capacity']:
        daily[k+'_minutes']=arrays[k].reshape(1096,1440).sum(axis=1)
    frame=pd.DataFrame(daily);frame.to_csv(output/'gas-daily.csv',index=False,float_format='%.15g')
    annual=[]
    for year in [2015,2016,2017]:
        selected=frame.date_local.str.startswith(str(year))
        row={'timestamp_utc':f'{year}-01-01T08:00:00Z','datetime_local':f'{year}-01-01 00:00:00-08:00','home_id':home_id,'year':year}
        row.update({k:float(frame.loc[selected,k].sum()) for k in sums})
        annual.append(row)
    pd.DataFrame(annual).to_csv(output/'gas-annual-summary.csv',index=False,float_format='%.15g')
    events=write_events(home_id,output,arrays) if write_event_ledger else None
    diagnostics={
        'home_id':home_id,'rows':N,'days':1096,'clock':'UTC interval-start; fixed UTC-08:00 local time',
        'tank_parameters':{'capacity_L':capacity,'burner_BTU_h':rate,'recovery_efficiency':recovery,'UA_W_per_K':ua},
        'heating_assignment':assignment,'annual':annual,'gas_event_count':events,
        'tank_draw_over_capacity_minutes':int(arrays['tank_draw_over_capacity'].sum()),
        'warm40_target_missed_minutes':int(arrays['warm40_target_missed'].sum()),
        'washer30_target_missed_minutes':int(arrays['washer30_target_missed'].sum()),
        'minimum_tank_C':float(min(arrays['tank_start_C'].min(),arrays['tank_end_C'].min())),
        'maximum_tank_C':float(max(arrays['tank_start_C'].max(),arrays['tank_end_C'].max())),
        'maximum_tank_draw_L':float(arrays['tank_draw_L'].max()),
        'max_abs_tank_balance_residual_kJ':float(np.max(np.abs(arrays['tank_balance_residual_kJ']))),
        'whole_run_tank_balance_residual_kJ':float(arrays['tank_storage_change_kJ'].sum()-(recovery*arrays['dhw_gas_GJ'].sum()*1e6-arrays['tank_standby_kJ'].sum()-arrays['tank_draw_heat_kJ'].sum())),
        'minute_and_year_state_continuity':bool(np.array_equal(arrays['tank_start_C'][1:],arrays['tank_end_C'][:-1])),
        'gas_end_use_sum_matches':True,'useful_heat_split_matches_native':True,
        'thermal_engine':'same arithmetic order as H05, direct-array writes',
        'elapsed_seconds':time.monotonic()-started}
    (output/'gas-validation.json').write_text(json.dumps(diagnostics,indent=2)+'\n')
    provenance={'home_id':home_id,'code_sha256':sha(Path(__file__)),'heating_assignment':assignment,
                'source_npz':str(source_npz) if not isinstance(source_npz,dict) else 'supplied arrays',
                'source_npz_sha256':sha(source_npz) if not isinstance(source_npz,dict) else None,
                'water_request_sha256':sha(water_npz) if not isinstance(water_npz,dict) else None,
                'record_sha256':hashlib.sha256(json.dumps(record,sort_keys=True,default=str).encode()).hexdigest(),
                'source_boundaries':'Native gas_heat_delivered_W is split into furnace, boiler and fireplace useful heat using recorded electrical auxiliary activation and confirmed capacity rules before applying each assigned efficiency.',
                'one_way_tank_feedback':'Existing indoor temperatures are fixed; tank standby heat is not fed back to the electrical/HVAC run.',
                'delivery_flags':'Missed temperature targets are retained and counted; draws are never modified to force target attainment.'}
    (output/'gas-provenance.json').write_text(json.dumps(provenance,indent=2)+'\n')
    return diagnostics


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home',required=True);parser.add_argument('--record',type=Path,required=True)
    parser.add_argument('--source',type=Path,required=True);parser.add_argument('--water',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--assignments',type=Path)
    parser.add_argument('--skip-events',action='store_true');args=parser.parse_args()
    data=json.loads(args.record.read_text());data=data.get('homes',data)
    record=data[args.home] if args.home in data else data
    result=generate_home(args.home,args.output,record,args.source,args.water,assignment_path=args.assignments,write_event_ledger=not args.skip_events)
    print(json.dumps({k:result[k] for k in ['home_id','rows','warm40_target_missed_minutes','washer30_target_missed_minutes','elapsed_seconds']},indent=2))
