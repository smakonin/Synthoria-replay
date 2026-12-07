"""Production gas generation with the promoted40-layer storage-heater model.

Old township_gas.py, the pilot, source arrays and archived mixed run are retained.
Tank sizes/UA are read from the updated frozen record, never inferred by lookup.
"""
from __future__ import annotations
import argparse
from dataclasses import asdict
from datetime import datetime,timedelta,timezone
import hashlib,json
from pathlib import Path
import time
import numpy as np
import pandas as pd

from heating_assignments import load as load_assignment
from h05_gas import clock_slice
from township_gas import split_useful_heat
from production_stratified_tank import Parameters,simulate,sha,FIELDS

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
N=1096*1440
ORIGIN=datetime(2015,1,1,8,tzinfo=timezone.utc)
LOCAL=timezone(timedelta(hours=-8))
DEFAULT_ASSIGNMENTS=ROOT/'.private/stratified-utilities-run/input-cache/heating-efficiency-assignments.json'
ALIASES={
 'tank_start_C':'mean_tank_start_C','tank_end_C':'mean_tank_end_C',
 'delivered40_C':'delivered40_mean_C','delivered30_C':'delivered30_mean_C',
 'tank_standby_kJ':'standby_kJ','tank_draw_heat_kJ':'draw_heat_kJ',
 'tank_storage_change_kJ':'stored_change_kJ','tank_balance_residual_kJ':'balance_residual_kJ'}
FLAG_COLUMNS={
 'warm40_any_substep_missed_minutes':'warm40_target_missed',
 'warm40_mean_target_missed_minutes':'warm40_mean_target_missed',
 'warm40_material_any_substep_minutes':'warm40_material_shortfall',
 'washer30_any_substep_missed_minutes':'washer30_target_missed',
 'washer30_mean_target_missed_minutes':'washer30_mean_target_missed',
 'washer30_material_any_substep_minutes':'washer30_material_shortfall',
 'tank_minute_draw_above_nominal_volume_minutes':'tank_draw_over_capacity'}
SUM_COLUMNS=['total_gas_GJ','space_heating_gas_GJ','boiler_gas_GJ','furnace_gas_GJ','fireplace_gas_GJ',
 'dhw_gas_GJ','cooking_gas_GJ','space_heating_useful_heat_kJ','boiler_useful_heat_kJ',
 'furnace_useful_heat_kJ','fireplace_useful_heat_kJ','tank_draw_L','mixed40_tank_L','mixed30_tank_L',
 'tank_standby_kJ','tank_draw_heat_kJ','tank_storage_change_kJ','miss40_duration_min',
 'material40_duration_min','miss30_duration_min','material30_duration_min','deficit40_L_K','deficit30_L_K']

def load_arrays(value):
 if isinstance(value,dict):return value
 with np.load(value) as z:return {k:z[k] for k in z.files}

def instant(seconds):
 utc=ORIGIN+timedelta(seconds=float(seconds))
 return utc.isoformat(timespec='milliseconds').replace('+00:00','Z'),utc.astimezone(LOCAL).isoformat(sep=' ',timespec='milliseconds')

def event_row(home,label,a,b,fuel,*,activity='',source='',basis='native minute activation',censored=False):
 u,l=instant(a);ue,le=instant(b)
 return {'timestamp_utc':u,'datetime_local':l,'end_utc_exclusive':ue,'end_local_exclusive':le,
  'home_id':home,'event_id':f'{home}-{label}-{a:g}','activity_id':activity,
  'end_use':label,'fuel_GJ':fuel,'source_index':source,'duration_seconds':b-a,
  'temporal_basis':basis,'right_boundary_censored':censored}

def write_events(home,output,a,fire,rate):
 events=[];raw=ROOT/f'.private/native-household-run/H{int(home[-2:]):02}/{home}'
 meals=json.loads((raw/'meals.json').read_text())
 for j,e in enumerate(meals):
  if not e.get('range_on') or e['start']>=N:continue
  lo,hi=max(0,e['start']),min(N,e['end']);fuel=float(a['cooking_gas_GJ'][lo:hi].sum())
  if fuel<=0:continue
  activity=f"{home}-meal-{e['kind']}-{e['start']}"
  row=event_row(home,'cooking',lo*60,hi*60,fuel,activity=activity,source=j,censored=e['end']>N)
  row['event_id']=activity+'-gas-range';events.append(row)
 for label in ['boiler','furnace','fireplace']:
  active=a[label+'_gas_GJ']>0;edges=np.diff(np.r_[False,active,False].astype(np.int8))
  for lo,hi in zip(np.flatnonzero(edges==1),np.flatnonzero(edges==-1)):
   row=event_row(home,label,int(lo)*60,int(hi)*60,float(a[label+'_gas_GJ'][lo:hi].sum()),censored=hi==N)
   row['event_id']=f'{home}-{label}-{int(lo)}' # Retain archived native-minute event identifiers.
   events.append(row)
 # Each state is the burner's actual state for one2.5s solver interval.
 edges=np.diff(np.r_[np.uint8(0),fire,np.uint8(0)].astype(np.int8))
 firing_W=rate*1055.05585262/3600
 for lo,hi in zip(np.flatnonzero(edges==1),np.flatnonzero(edges==-1)):
  events.append(event_row(home,'dhw-burner',int(lo)*2.5,int(hi)*2.5,
   firing_W*(int(hi)-int(lo))*2.5/1e9,basis='2.5-second burner state',censored=hi==N*24))
 frame=pd.DataFrame(events).sort_values(['timestamp_utc','event_id'])
 frame.to_csv(output/'gas-events.csv',index=False,float_format='%.15g')
 for label,key in [('cooking','cooking_gas_GJ'),('boiler','boiler_gas_GJ'),('furnace','furnace_gas_GJ'),
                   ('fireplace','fireplace_gas_GJ'),('dhw-burner','dhw_gas_GJ')]:
  assert abs(float(frame.loc[frame.end_use==label,'fuel_GJ'].sum())-float(a[key].sum()))<1e-8,(home,label)
 return len(frame)

def schema():
 return {'model':'central40-node stratified production,2.5s control/integration',
  'rows_per_minute_array':N,'orientation':'node0 bottom;node39 top',
  'legacy_aliases':ALIASES,
  'special_aliases':{'warm40_target_missed':'miss40_duration_min>0;any below-target substep,not the old start-of-minute flag',
   'washer30_target_missed':'miss30_duration_min>0;any below-target substep',
   'tank_burner_on':'burner_fraction>0;any firing within minute',
   'direct_tank_delivered_C':'outlet_mean_C when direct_tank_L>0;otherwise NaN',
   'tank_draw_over_capacity':'minute withdrawal exceeds nominal volume;informational,not stratified per-step capacity failure'},
  'target_tolerance_C':1e-9,'material_thresholds_C':{'warm40':39.5,'washer30':29.5},
  'delivery_semantics':'Volume-weighted mean and substep minimum are separate;constant within-minute fixture rates are integrated in2.5s steps.',
  'checkpoints':'gas-tank-checkpoints.npz and water-heater-node-checkpoints.csv:local midnights plus final endpoint;node00 bottom to node39 top;burner is previous interval state.',
  'burner_states':'gas-burner-substeps.npz:packed_on,shape,step_seconds;little-bit-order contiguous minute-major2.5s states.',
  'time':'UTC interval-start and fixed UTC-08:00 local;gas event timestamps include milliseconds',
  'thermal_fields':FIELDS,'daily_flag_count_fields':FLAG_COLUMNS}

def generate_home(home_id,output,record,source_npz,water_npz,*,assignment_path=None,write_event_ledger=True):
 started=time.monotonic();output=Path(output);output.mkdir(parents=True,exist_ok=True)
 h=record.get('values',record);assert h['Synthoria home ID']==home_id
 assignment=load_assignment(home_id,assignment_path or DEFAULT_ASSIGNMENTS)
 source,requests=load_arrays(source_npz),load_arrays(water_npz)
 for k in ['indoor_C','inlet_C','gas_heat_delivered_W','gas_range_input_W','primary_gas_aux_W','supplemental_boiler_pump_W']:
  assert source[k].shape==(N,) and np.isfinite(source[k]).all(),(home_id,k)
 assert float(np.max(source['inlet_C']))<30.,'Production targets assume the frozen inlet curve below30C.'
 for k in ['cold_L','warm40_L','washer30_L','direct_tank_L','domestic_L']:
  assert requests[k].shape==(N,) and np.isfinite(requests[k]).all() and (requests[k]>=0).all(),(home_id,k)
 assert np.allclose(requests['domestic_L'],sum(requests[k] for k in ['cold_L','warm40_L','washer30_L','direct_tank_L']))
 params=Parameters(capacity_L=float(h['Confirmed hot water tank capacity (L)']),
  rated_BTU_h=float(h['Confirmed water heater burner input (BTU/h)']),
  eta=float(h['Confirmed water heater recovery efficiency']),
  ua_W_K=float(h['Confirmed tank standby heat-loss coefficient (W/K)']))
 assert params.nodes==40 and params.substeps==24 and params.eta==.78
 assert assignment['water_heater']['model_parameters']==asdict(params),(home_id,'record/register model parameters differ')
 assert h['Confirmed water heater burner restart (°C)']==55 and h['Confirmed water heater storage setpoint (°C)']==60
 inputs={k:requests[k] for k in ['warm40_L','washer30_L','direct_tank_L']}
 inputs.update(indoor_C=source['indoor_C'],inlet_C=source['inlet_C'])
 thermal=simulate(inputs,params,capture_burner=True,checkpoint_stride=1440)
 a=thermal['minute'];fire=thermal['burner_substep_on']
 for alias,key in ALIASES.items():a[alias]=a[key]
 a['direct_tank_delivered_C']=np.where(requests['direct_tank_L']>0,a['outlet_mean_C'],np.nan)
 a['tank_burner_on']=a['burner_fraction']>0
 a['warm40_target_missed']=a['miss40_duration_min']>0
 a['washer30_target_missed']=a['miss30_duration_min']>0
 a['warm40_mean_target_missed']=(requests['warm40_L']>0)&(a['delivered40_mean_C']<40-1e-9)
 a['washer30_mean_target_missed']=(requests['washer30_L']>0)&(a['delivered30_mean_C']<30-1e-9)
 a['warm40_material_shortfall']=a['material40_duration_min']>0
 a['washer30_material_shortfall']=a['material30_duration_min']>0
 a['tank_draw_over_capacity']=a['tank_draw_L']>params.capacity_L
 useful=split_useful_heat(home_id,h,source,assignment);a.update(useful)
 for kind in ['boiler','furnace','fireplace']:
  eta=assignment['gas_efficiency_HHV'][kind]
  if eta is None:assert not useful[kind+'_useful_heat_kJ'].any(),(home_id,kind)
  a[kind+'_gas_GJ']=useful[kind+'_useful_heat_kJ']/eta/1e6 if eta else np.zeros(N)
 a['space_heating_gas_GJ']=sum(a[k+'_gas_GJ'] for k in ['boiler','furnace','fireplace'])
 a['space_heating_useful_heat_kJ']=sum(useful.values())
 a['cooking_gas_GJ']=source['gas_range_input_W']*.06/1e6
 if h['Cooking fuel']=='Electricity':assert not a['cooking_gas_GJ'].any()
 else:assert h['Cooking fuel']=='Natural gas' and set(np.unique(source['gas_range_input_W']))<={0.,3000.}
 a['total_gas_GJ']=a['space_heating_gas_GJ']+a['dhw_gas_GJ']+a['cooking_gas_GJ']
 for k in ['domestic_L','cold_L','warm40_L','washer30_L','direct_tank_L']:a[k]=requests[k]
 a['indoor_C'],a['inlet_C']=source['indoor_C'],source['inlet_C']
 assert np.max(np.abs(a['tank_draw_L']-a['mixed40_tank_L']-a['mixed30_tank_L']-a['direct_tank_L']))<1e-10
 for start,end in [('mean_tank_start_C','mean_tank_end_C'),('outlet_start_C','outlet_end_C'),('sensor_start_C','sensor_end_C')]:
  assert np.array_equal(a[start][1:],a[end][:-1]),(home_id,start)
 tmp=output/'gas-results.tmp.npz';np.savez_compressed(tmp,**a);tmp.replace(output/'gas-results.npz')
 np.savez_compressed(output/'gas-tank-checkpoints.npz',minute_indices=thermal['checkpoint_minute_indices'],
  nodes_C=thermal['checkpoint_nodes_C'],burner_on=thermal['checkpoint_burner_on'],
  initial_nodes_C=np.full(40,60.),final_nodes_C=thermal['final_nodes_C'])
 checkpoint_times=[ORIGIN+timedelta(minutes=int(i)) for i in thermal['checkpoint_minute_indices']]
 checkpoint_frame={'timestamp_utc':[x.isoformat(timespec='seconds').replace('+00:00','Z') for x in checkpoint_times],
  'datetime_local':[x.astimezone(LOCAL).isoformat(sep=' ',timespec='seconds') for x in checkpoint_times],
  'home_id':home_id,'minute_index':thermal['checkpoint_minute_indices'],
  'burner_state':thermal['checkpoint_burner_on'].astype(bool)}
 checkpoint_frame.update({f'node{j:02d}_C':thermal['checkpoint_nodes_C'][:,j] for j in range(40)})
 pd.DataFrame(checkpoint_frame).to_csv(output/'water-heater-node-checkpoints.csv',index=False,float_format='%.15g')
 np.savez_compressed(output/'gas-burner-substeps.npz',packed_on=np.packbits(fire,bitorder='little'),
  shape=np.array([N,24]),step_seconds=np.array(2.5))
 utc,local=clock_slice(0,N)
 daily={'timestamp_utc':utc[::1440],'datetime_local':local[::1440],
  'date_local':[str(x)[:10] for x in local[::1440]],'home_id':home_id}
 for k in SUM_COLUMNS:daily[k]=a[k].reshape(1096,1440).sum(axis=1)
 for name,key in FLAG_COLUMNS.items():daily[name]=a[key].reshape(1096,1440).sum(axis=1)
 daily['requested40_minutes']=(a['warm40_L']>0).reshape(1096,1440).sum(axis=1)
 daily['requested30_minutes']=(a['washer30_L']>0).reshape(1096,1440).sum(axis=1)
 daily['deficit40_kWh']=daily['deficit40_L_K']*4.186/3600
 daily['deficit30_kWh']=daily['deficit30_L_K']*4.186/3600
 for key in ['mean_tank_start_C','sensor_start_C','outlet_start_C']:daily[key]=a[key][::1440]
 for key in ['mean_tank_end_C','sensor_end_C','outlet_end_C']:daily[key]=a[key][1439::1440]
 frame=pd.DataFrame(daily);frame.to_csv(output/'gas-daily.csv',index=False,float_format='%.15g')
 annual=[]
 for year in [2015,2016,2017]:
  chosen=frame.date_local.str.startswith(str(year));row={'timestamp_utc':f'{year}-01-01T08:00:00Z',
   'datetime_local':f'{year}-01-01 00:00:00-08:00','home_id':home_id,'year':year}
  for k in SUM_COLUMNS+list(FLAG_COLUMNS)+['requested40_minutes','requested30_minutes','deficit40_kWh','deficit30_kWh']:
   row[k]=float(frame.loc[chosen,k].sum())
  annual.append(row)
 pd.DataFrame(annual).to_csv(output/'gas-annual-summary.csv',index=False,float_format='%.15g')
 events=write_events(home_id,output,a,fire,params.rated_BTU_h) if write_event_ledger else None
 diagnostics={'home_id':home_id,'rows':N,'days':1096,'clock':'UTC interval-start;fixed UTC-08:00 local',
  'tank_parameters':asdict(params),'thermal_summary':thermal['summary'],'annual':annual,'gas_event_count':events,
  'warm40_any_substep_missed_minutes':int(a['warm40_target_missed'].sum()),
  'warm40_mean_target_missed_minutes':int(a['warm40_mean_target_missed'].sum()),
  'warm40_material_any_substep_minutes':int(a['warm40_material_shortfall'].sum()),
  'washer30_any_substep_missed_minutes':int(a['washer30_target_missed'].sum()),
  'tank_draw_over_capacity_minutes':int(a['tank_draw_over_capacity'].sum()),
  'minimum_tank_mean_C':float(a['mean_tank_min_C'].min()),
  'maximum_tank_mean_C':float(a['mean_tank_max_C'].max()),
  'max_abs_tank_balance_residual_kJ':float(np.max(np.abs(a['tank_balance_residual_kJ']))),
  'minute_and_year_state_continuity':True,'gas_end_use_sum_matches':True,
  'checkpoint_rows':len(thermal['checkpoint_minute_indices']),'elapsed_seconds':time.monotonic()-started}
 (output/'gas-validation.json').write_text(json.dumps(diagnostics,indent=2,allow_nan=False)+'\n')
 provenance={'home_id':home_id,'code_sha256':sha(Path(__file__)),
  'engine_sha256':sha(HERE/'production-stratified-thermal.c'),'binding_sha256':sha(HERE/'production_stratified_tank.py'),
  'gas_split_helper_sha256':sha(HERE/'township_gas.py'),'source_npz_sha256':sha(source_npz) if not isinstance(source_npz,dict) else None,
  'water_request_sha256':sha(water_npz) if not isinstance(water_npz,dict) else None,
  'record_sha256':hashlib.sha256(json.dumps(record,sort_keys=True,default=str).encode()).hexdigest(),
  'heating_assignment':assignment,'thermal_parameters':asdict(params),'schema':schema(),
  'source_boundaries':'Native useful space heat and range fuel preserved;DHW recomputed using revised tank assignments and the promoted model.',
  'one_way_tank_feedback':'Existing indoor/HVAC history remains fixed;no tank heat feedback,pipe losses or pilot fuel added.',
  'temperature_meaning':'Whole-tank mean,outlet and sensor states differ;minute means,minima,durations and flags are explicitly separate.',
  'prior_run':'Archived mixed model and pilot are preserved;H05gas/bills now change and no H05mixed-output parity is claimed.'}
 (output/'gas-provenance.json').write_text(json.dumps(provenance,indent=2)+'\n')
 return diagnostics

if __name__=='__main__':
 p=argparse.ArgumentParser(description=__doc__)
 for key in ['home','record','source','water','output']:p.add_argument('--'+key,required=True,type=str if key=='home' else Path)
 p.add_argument('--assignments',type=Path);p.add_argument('--skip-events',action='store_true');args=p.parse_args()
 records=json.loads(args.record.read_text());record=records.get('homes',records)[args.home]
 print(json.dumps(generate_home(args.home,args.output,record,args.source,args.water,
  assignment_path=args.assignments,write_event_ledger=not args.skip_events),indent=2))
