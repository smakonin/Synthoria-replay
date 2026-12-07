"""Stage the production stratified utility release as plain synchronized CSVs."""
from pathlib import Path
import csv
import hashlib
import json
import shutil

import numpy as np
import pandas as pd

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
RUN=ROOT/'.private/stratified-utilities-run'
RELEASE=ROOT/'final_dataset'
FINAL=RUN/'release-staging'
HOMES=[f'SYN-H{i:02d}' for i in range(1,57)]
N=1096*1440
ORIGIN=np.datetime64('2015-01-01T08:00:00')
SPECS={
 'water_total':('household-water-total-minute.csv','L in each one-minute interval; numeric L/min'),
 'tank_draw':('household-water-tank-withdrawal-minute.csv','L in each one-minute interval; subset of domestic water'),
 'gas_total':('household-gas-total-minute.csv','GJ fuel input in each one-minute interval'),
 'gas_space':('household-gas-space-heating-minute.csv','GJ fuel input in each one-minute interval'),
 'gas_dhw':('household-gas-water-heating-minute.csv','GJ fuel input in each one-minute interval'),
 'gas_cooking':('household-gas-cooking-minute.csv','GJ fuel input in each one-minute interval'),
 'useful_heat':('household-gas-useful-heat-minute.csv','W of useful space heat delivered by gas equipment; input to efficiency scenarios')}


def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def clocks(a,b):
    t=ORIGIN+np.arange(a,b)*np.timedelta64(1,'m')
    return np.datetime_as_string(t,unit='s',timezone='UTC'),np.char.add(np.char.replace(np.datetime_as_string(t-np.timedelta64(8,'h'),unit='s'),'T',' '),'-08:00')


def export():
    FINAL.mkdir(parents=True,exist_ok=True)
    records=json.loads((RUN/'input-cache/records.json').read_text())
    assert set(records)==set(HOMES)
    for hid in HOMES:assert (RUN/'homes'/hid/'run-complete.json').exists(),hid
    directory=RUN/'export-arrays';directory.mkdir(exist_ok=True)
    mats={k:np.lib.format.open_memmap(directory/(k+'.npy'),mode='w+',dtype='float64',shape=(N,56)) for k in SPECS}
    yard_path=RELEASE/'lawn-water/parcel-minute-litres.csv.gz'
    parcels=pd.read_csv(yard_path,nrows=0).columns.tolist()[1:]
    with (ROOT/'Design/proposed-parcel-lawn-areas.csv').open() as stream:
        lawn={r['parcel_id']:r for r in csv.DictReader(stream)}
    assert len(lawn)==54
    yard=np.lib.format.open_memmap(directory/'irrigation.npy',mode='w+',dtype='float64',shape=(N,len(parcels)))
    pos=0
    for frame in pd.read_csv(yard_path,chunksize=64000):
        end=pos+len(frame);assert end<=N
        utc,_=clocks(pos,end)
        assert pd.DatetimeIndex(pd.to_datetime(frame.timestamp,utc=True)).equals(pd.DatetimeIndex(pd.to_datetime(utc,utc=True)))
        yard[pos:end]=frame[parcels].to_numpy();pos=end
    assert pos==N;yard.flush()
    shared_non_owners={'SYN-H21','SYN-H49'}
    events=FINAL/'household-utility-events';events.mkdir(exist_ok=True)
    diagnostics=FINAL/'household-utility-validation';diagnostics.mkdir(exist_ok=True)
    daily_rows=[];home_reports=[];exception_rows=[];checkpoints=[]
    for j,hid in enumerate(HOMES):
        folder=RUN/'homes'/hid;h=records[hid]['values']
        with np.load(folder/'water-request-minute.npz') as z:w={k:z[k] for k in z.files if z[k].ndim}
        with np.load(folder/'gas-results.npz') as z:g={k:z[k] for k in z.files}
        parcel=h['Parcel ID'];assert parcel in lawn,(hid,parcel)
        if parcel not in parcels:
            assert float(lawn[parcel]['proposed_watered_lawn_m2'])==0 and lawn[parcel]['waters_lawn']=='no',(hid,parcel)
        irrigation=np.zeros(N) if hid in shared_non_owners or parcel not in parcels else yard[:,parcels.index(parcel)]
        assert np.allclose(w['domestic_L'],sum(w[k] for k in ['shower_L','bath_L','toilet_L','bathroom_tap_L','kitchen_tap_L','washer_L','dishwasher_L','manual_dishwashing_L']))
        assert np.all(g['tank_draw_L']<=w['domestic_L']+1e-8)
        assert np.allclose(g['total_gas_GJ'],g['space_heating_gas_GJ']+g['dhw_gas_GJ']+g['cooking_gas_GJ'])
        mats['water_total'][:,j]=w['domestic_L']+irrigation
        mats['tank_draw'][:,j]=g['tank_draw_L']
        for target,key in [('gas_total','total_gas_GJ'),('gas_space','space_heating_gas_GJ'),('gas_dhw','dhw_gas_GJ'),('gas_cooking','cooking_gas_GJ')]:mats[target][:,j]=g[key]
        mats['useful_heat'][:,j]=g['space_heating_useful_heat_kJ']*1000/60
        water_daily=pd.read_csv(folder/'water-daily.csv')
        gas_daily=pd.read_csv(folder/'gas-daily.csv')
        assert len(water_daily)==len(gas_daily)==1096
        assert np.array_equal(water_daily.timestamp_utc,gas_daily.timestamp_utc)
        d=water_daily.copy()
        d['parcel_id']=parcel;d['water_supply']=h['Water supply']
        d['irrigation_L']=np.asarray(irrigation).reshape(1096,1440).sum(axis=1)
        d['total_water_L']=d['domestic_L']+d['irrigation_L']
        d['tank_draw_L']=g['tank_draw_L'].reshape(1096,1440).sum(axis=1)
        for key in gas_daily.columns:
            if key not in ['timestamp_utc','datetime_local','date_local','home_id'] and key not in d.columns:d[key]=gas_daily[key]
        daily_rows.append(d)
        for name in ['water-events.csv','gas-events.csv','shower-trials.csv','toilet-trials.csv','bath-trials.csv']:
            if (folder/name).exists():shutil.copy2(folder/name,events/(hid+'-'+name))
        for name in ['water-generation.json','water-reuse.json','gas-validation.json','gas-provenance.json','run-complete.json']:
            shutil.copy2(folder/name,diagnostics/(hid+'-'+name))
        bad=np.flatnonzero(g['warm40_target_missed']|g['washer30_target_missed']|g['tank_draw_over_capacity'])
        exception_fields=['delivered40_mean_C','delivered40_min_C','miss40_duration_min','material40_duration_min',
          'deficit40_L_K','delivered30_mean_C','delivered30_min_C','miss30_duration_min','material30_duration_min',
          'deficit30_L_K','mean_tank_start_C','outlet_start_C','sensor_start_C','inlet_C','tank_draw_L',
          'warm40_target_missed','warm40_mean_target_missed','warm40_material_shortfall',
          'washer30_target_missed','washer30_mean_target_missed','washer30_material_shortfall','tank_draw_over_capacity']
        for i in bad:
            utc,local=clocks(int(i),int(i)+1)
            row={'timestamp_utc':utc[0],'datetime_local':local[0],'home_id':hid,
                 'requested40_L':w['warm40_L'][i],'requested30_L':w['washer30_L'][i]}
            row.update({k:bool(g[k][i]) if g[k].dtype.kind=='b' else float(g[k][i]) for k in exception_fields})
            row['deficit40_kWh']=row.pop('deficit40_L_K')*4.186/3600
            row['deficit30_kWh']=row.pop('deficit30_L_K')*4.186/3600
            exception_rows.append(row)
        checkpoints.append(pd.read_csv(folder/'water-heater-node-checkpoints.csv'))
        home_reports.append({'home_id':hid,'parcel_id':parcel,'irrigation_owner':hid not in shared_non_owners,
          'domestic_water_L':float(w['domestic_L'].sum()),'irrigation_L':float(irrigation.sum()),
          'tank_draw_L':float(g['tank_draw_L'].sum()),'gas_GJ':float(g['total_gas_GJ'].sum()),
          'DHW_gas_GJ':float(g['dhw_gas_GJ'].sum()),
          'warm40_any_substep_missed_minutes':int(g['warm40_target_missed'].sum()),
          'warm40_mean_target_missed_minutes':int(g['warm40_mean_target_missed'].sum()),
          'warm40_below_target_duration_min':float(g['miss40_duration_min'].sum()),
          'warm40_material_duration_min':float(g['material40_duration_min'].sum()),
          'washer30_any_substep_missed_minutes':int(g['washer30_target_missed'].sum()),
          'washer30_below_target_duration_min':float(g['miss30_duration_min'].sum()),
          'minimum_tank_mean_C':float(g['mean_tank_start_C'].min()),
          'minimum_outlet_C':float(g['outlet_min_C'].min()),
          'deficit40_kWh':float(g['deficit40_L_K'].sum()*4.186/3600),
          'water_generation':json.loads((folder/'water-generation.json').read_text()),
          'gas_validation':json.loads((folder/'gas-validation.json').read_text())})
        print('Assembled',hid,flush=True)
    assert np.isclose(sum(r['irrigation_L'] for r in home_reports),yard.sum(),atol=1e-6)
    for matrix in mats.values():matrix.flush()
    files=[]
    for key,(name,units) in SPECS.items():
        target=FINAL/name;temporary=FINAL/('.'+name+'.partial')
        with temporary.open('w') as stream:
            for a in range(0,N,32000):
                b=min(N,a+32000);utc,local=clocks(a,b)
                frame=pd.DataFrame(np.asarray(mats[key][a:b]),columns=HOMES)
                frame.insert(0,'datetime_local',local);frame.insert(0,'timestamp_utc',utc)
                frame.to_csv(stream,index=False,header=a==0,float_format='%.15g')
        temporary.replace(target)
        files.append({'path':name,'rows':N,'homes':56,'columns':58,'units':units,'bytes':target.stat().st_size,'sha256':sha(target)})
        print('Exported',name,target.stat().st_size,flush=True)
    all_daily=pd.concat(daily_rows,ignore_index=True).sort_values(['timestamp_utc','home_id'])
    all_daily.to_csv(FINAL/'household-utilities-daily.csv',index=False,float_format='%.15g')
    exception_columns=['timestamp_utc','datetime_local','home_id','requested40_L','requested30_L']
    exception_columns += [k for k in exception_fields if k not in ['deficit40_L_K','deficit30_L_K']]
    exception_columns += ['deficit40_kWh','deficit30_kWh']
    pd.DataFrame(exception_rows,columns=exception_columns).sort_values(['timestamp_utc','home_id']).to_csv(FINAL/'household-water-heater-exceptions.csv',index=False,float_format='%.15g')
    node_frame=pd.concat(checkpoints,ignore_index=True).sort_values(['timestamp_utc','home_id'])
    assert len(node_frame)==1097*56 and not node_frame.duplicated(['home_id','timestamp_utc']).any()
    node_frame.to_csv(FINAL/'household-water-heater-node-checkpoints.csv',index=False,float_format='%.15g')
    register=RUN/'input-cache'
    for extension in ['csv','json']:shutil.copy2(register/('heating-efficiency-assignments.'+extension),FINAL/('household-heating-efficiency.'+extension))
    shutil.copy2(HERE/'production-stratified-schema.json',FINAL/'household-water-heater-schema.json')
    totals={k:sum(r[k] for r in home_reports) for k in ['domestic_water_L','irrigation_L','tank_draw_L','gas_GJ','DHW_gas_GJ','warm40_any_substep_missed_minutes','warm40_mean_target_missed_minutes','warm40_below_target_duration_min','warm40_material_duration_min','washer30_any_substep_missed_minutes','washer30_below_target_duration_min','deficit40_kWh']}
    receipt={'homes':56,'minute_rows_per_wide_file':N,'days':1096,'home_minute_intervals':N*56,
      'clock':'UTC interval starts and fixed UTC-08:00 local time','start_utc':'2015-01-01T08:00:00Z','end_exclusive_utc':'2018-01-01T08:00:00Z',
      'wide_files':files,'totals':totals,'home_reports':home_reports,
      'exception_rows':len(exception_rows),'source_irrigation_sha256':sha(yard_path),
      'source_lawn_allocation_sha256':sha(ROOT/'Design/proposed-parcel-lawn-areas.csv'),
      'frozen_workbook_sha256':sha(RUN/'input-cache/Synthoria Home Inputs.xlsx'),
      'assignment_sha256':sha(FINAL/'household-heating-efficiency.json'),
      'thermal_model':{'nodes':40,'integration_seconds':2.5,'sensor_height_fraction':.3,'inlet_mixing_fraction':.2,'heated_fraction':.2,'flue_fraction':0.,'temperature_semantics':'Whole-tank mean, top outlet, sensor and fixture delivery are distinct; mean/minimum/duration fields are explicit.','shortfall_flag':'Any below-target 2.5s thermal substep with positive minute-average request; not the archived mixed start-of-minute flag.','subminute_input':'Original minute volumes uniformly distributed; no reconstructed within-minute fixture ordering.'},
      'checkpoint_rows':len(node_frame),'scope_limits':['Synthetic parameter assignments and event models, not observed donor efficiencies or independently validated population realism.',
       'Tank withdrawals are a subset of domestic water; parcel irrigation is allocated once to its supplying home.',
       'Indoor/HVAC histories remain fixed, with no tank standby feedback.',
       'Missed fixture-temperature targets are retained and reported, not silently repaired.'],
      'exporter_sha256':sha(Path(__file__))}
    (FINAL/'household-utilities-generation.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print(json.dumps({'wide_files':len(files),'totals':totals,'exception_rows':len(exception_rows)},indent=2))


if __name__=='__main__':export()
