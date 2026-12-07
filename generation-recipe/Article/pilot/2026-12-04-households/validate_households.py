"""Independent saved-output checks for the actual-equipment household pilot.

No generator summary values or thermal implementation are used to derive the
energy/heat identities. Generation summaries are reconciled only afterwards.
"""
from pathlib import Path
from collections import defaultdict
from functools import lru_cache
from datetime import timezone,timedelta
import argparse,hashlib,json,tempfile
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parent
LOCAL=timezone(timedelta(hours=-8));RELEASE_START=pd.Timestamp('2015-01-01T08:00:00Z')
NAMES=['washer','dryer','dishwasher'];POWER_TOL=1e-4;ENERGY_TOL=1e-6;HEAT_TOL=1e-3
FROZEN=json.loads((ROOT/'inputs-audit-households.json').read_text())
HOMES=FROZEN['homes']
errors=defaultdict(float)


def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def close(name,a,b,tolerance):
    x=np.asarray(a);y=np.asarray(b)
    delta=float(np.max(np.abs(x-y))) if x.size else 0.
    errors[name]=max(errors[name],delta)
    assert delta<=tolerance,(name,delta,tolerance)


def read_csv(path,*,clock=True):
    f=pd.read_csv(path)
    assert list(f.columns[:2])==['timestamp_utc','datetime_local'],path
    if clock:
        t=pd.DatetimeIndex(pd.to_datetime(f.timestamp_utc,utc=True,format='ISO8601'))
        local=pd.DatetimeIndex(pd.to_datetime(f.datetime_local,utc=True,format='ISO8601'))
        assert not t.isna().any() and np.array_equal(t.asi8,local.asi8),(path,'clock equivalence')
        expected=(t-pd.Timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S-08:00')
        assert np.array_equal(expected.to_numpy(),f.datetime_local.to_numpy()),(path,'fixedPST text')
        return f,t
    return f


@lru_cache(maxsize=1)
def cache(home_id):
    z=np.load(ROOT/'cache'/f'{home_id}-inputs.npz',allow_pickle=False)
    names=['awake','asleep','adults_awake','morning_window_close','fixed_sensible_gains_W',
        'gas_range_input_W','other_end_label','other_start_label','guide_block_end_label','guide_block_start_label']
    result={k:z[k] for k in names};z.close();return result


@lru_cache(maxsize=1)
def weather():
    t,ti=read_csv(ROOT/'weather/castlegar-hourly-2015-2017.csv')
    w,wi=read_csv(ROOT/'weather/castlegar-wind-hourly.csv')
    assert np.array_equal(ti.asi8,wi.asi8)
    assert np.all(np.diff(ti.asi8)==3600000000000)
    return t,w,ti


@lru_cache(maxsize=3)
def source_waveforms(family):
    with np.load(ROOT/'inputs'/f'{family}.npz',allow_pickle=False) as z:
        watts=z['watts'];labels=z['labels']
        offsets=z['offsets'] if 'offsets' in z else None
        waves={}
        for i,name in enumerate(['fridge',*NAMES]):
            if not i:continue
            waves[name]=([watts[a:b] for a,b,label in zip(offsets[:-1],offsets[1:],labels) if label==i]
                if offsets is not None else [w for w in watts[labels==i,0]])
    return waves


def independent_carry(rows,n):
    result=np.zeros((n,3))
    for r in rows:
        wave=source_waveforms('whole_cycle')[r['channel']][r['source_index']].astype(float)
        start=int(r['start_s']);end=min(n*60,start+len(wave))
        if end<=0 or start>=n*60:continue
        # Use per-minute slice sums, rather than the generator's cumulative sums.
        for minute in range(max(0,start//60),min(n,(end+59)//60)):
            a=max(0,minute*60-start);b=min(len(wave),(minute+1)*60-start)
            result[minute,NAMES.index(r['channel'])]+=wave[a:b].sum(dtype=float)/60
    return result


def independent_new_events(events,n,family):
    result=np.zeros((n,3))
    for _,r in events.iterrows():
        start=int(r.start_s);keep=int(r.delivered_end_s)-start
        wave=source_waveforms(family)[r.channel][int(r.source_index)][:keep].astype(float)
        end=min(n*60,start+len(wave))
        for minute in range(start//60,min(n,(end+59)//60)):
            a=max(0,minute*60-start);b=min(len(wave),(minute+1)*60-start)
            result[minute,NAMES.index(r.channel)]+=wave[a:b].sum(dtype=float)/60
    return result


def validate_one(record):
    directory=ROOT/'runs'/record['run_id'];home=HOMES[record['home_id']]['values']
    power,t=read_csv(directory/'power-minute.csv');thermal,tt=read_csv(directory/'thermal-minute.csv')
    carry,ct=read_csv(directory/'history-carry.csv');events,et=read_csv(directory/'events.csv')
    requests=json.loads((directory/'requests.json').read_text())
    history=json.loads((directory/'history-carry-events.json').read_text())
    n=len(power);assert n==11520 and len(thermal)==n and len(carry)==n
    assert t[0]==pd.Timestamp(record['start']) and np.all(np.diff(t.asi8)==60000000000)
    assert np.array_equal(t.asi8,tt.asi8) and np.array_equal(t.asi8,ct.asi8)
    numeric=power.iloc[:,2:].to_numpy(float)
    assert np.isfinite(numeric).all()
    nonnegative=[c for c in power.columns[2:] if c!='grid_net_W']
    assert (power[nonnegative]>=0).all().all()
    required=['indoor_C','end_indoor_C','heating_electric_W','gas_aux_W','cooling_electric_W',
        'heating_delivered_W','electric_heating_delivered_W','gas_delivered_W','cooling_delivered_W',
        'envelope_W','occupant_gain_W','appliance_gain_W','window_ventilation_W','heating_setpoint_C',
        'heating_COP','cooling_COP']
    assert np.isfinite(thermal[required].to_numpy(float)).all()
    assert not thermal.window_ventilation_missing_inputs.any() and not thermal.seasonal_history_missing.any()
    consumption=['fridge_W','freezer_W','indoor_lighting_W','electronics_W','electric_range_W','private_ev_W',
        'washer_W','dryer_W','dishwasher_W','unassigned_other_W','heating_electric_W','gas_aux_W','cooling_electric_W']
    close('gross_component_W',power.gross_consumption_W,power[consumption].sum(axis=1),POWER_TOL)
    close('net_grid_W',power.grid_net_W,power.gross_consumption_W-power.pv_generation_W,POWER_TOL)
    close('import_export_W',power.grid_net_W,power.grid_import_W-power.grid_export_W,POWER_TOL)
    assert not ((power.grid_import_W>0)&(power.grid_export_W>0)).any()
    if home['PV installed']=='No':assert not power.pv_generation_W.any()
    else:assert power.pv_generation_W.max()<=float(home['PV size (kW DC)'])*1000+POWER_TOL
    assert power.private_ev_W.max()<=float(home['Home charging (kW)'])*1000+POWER_TOL
    if home['Dishwasher']!='Yes':assert not power.dishwasher_W.any()
    carry_values=carry[[name+'_W' for name in NAMES]].to_numpy(float)
    assert np.isfinite(carry_values).all() and (carry_values>=0).all()
    close('history_waveform_carry_W',carry_values,independent_carry(history,n),POWER_TOL)
    app=power[[name+'_W' for name in NAMES]].to_numpy(float)
    new=app-carry_values;assert new.min()>=-POWER_TOL
    close('native_waveform_prefix_W',new,independent_new_events(events,n,record['family']),POWER_TOL)
    assert not events.duplicated(['channel','event_id']).any()
    placed=[r for r in requests if r.get('status')=='placed']
    assert len(placed)==len(requests)==len(events),'No silent unplaceable or missing requests'
    event_map={r['event_id']:r for r in placed}
    offset=int((t[0]-RELEASE_START).total_seconds()/60)
    c={k:v[offset:offset+n] for k,v in cache(record['home_id']).items()}
    local=t.tz_convert(LOCAL)
    holiday_dates=set()
    for day in sorted(set(local.date)):
        for exception in FROZEN['school_calendar']:
            value=exception['values']
            if value['Weekday classification']=='Observed holiday' and value['First date'][:10]<=day.isoformat()<=value['Last date'][:10]:
                holiday_dates.add(day)
    holiday=np.isin(local.date,list(holiday_dates))
    baseline_electronics=8+80*((c['awake']>0)&(local.hour>=18)&(local.hour<22))
    # No paid work shifts on observed holidays, including the H34 WfH case.
    close('holiday_electronics_without_paid_work_W',power.electronics_W.to_numpy()[holiday],baseline_electronics[holiday],POWER_TOL)
    for _,row in events.iterrows():
        request=event_map[row.event_id]
        assert row.channel==request['channel'] and int(row.source_index)==request['source_index']
        assert int(row.start_s)==request['start_s']
        assert pd.Timestamp(row.timestamp_utc)==t[0]+pd.Timedelta(seconds=row.start_s)
        assert c['adults_awake'][int(row.start_s)//60]>0
        if row.channel=='dryer':
            partner=event_map[row.partner_event_id]
            minimum=partner['start_s']+max(2176,partner['reference_wave_seconds'])+300
            assert row.start_s>=minimum,'Dryer before common feasible washer end'
    for name in NAMES:
        close('event_delivered_energy_kwh',events.loc[events.channel==name,'delivered_kWh'].sum(),
            new[:,NAMES.index(name)].sum()/60000,ENERGY_TOL)
        r=sorted([x for x in placed if x['channel']==name],key=lambda x:x['start_s'])
        for first,second in zip(r,r[1:]):
            assert second['start_s']>=first['start_s']+max(2176,first['reference_wave_seconds'])
    if record['mode']=='guide_free':assert (events.status=='complete').all()
    else:
        desired=c['guide_block_'+record['clock']].reshape(-1,60).mean(axis=1)
        historical=carry_values.reshape(-1,60,3).sum(axis=(1,2))/60
        envelope=np.maximum(0,desired-historical)/1000
        delivered=(new.sum(axis=1)+power.unassigned_other_W.to_numpy()).reshape(-1,60).sum(axis=1)/60000
        close('guided_residual_hour_kwh',envelope,delivered,ENERGY_TOL)
    if record['mode']=='guide_free':close('free_other_calibration_W',power.unassigned_other_W,c['other_'+record['clock']],POWER_TOL)
    wf,wind,wt=weather();seconds=(t-wt[0]).total_seconds().to_numpy()
    outside=np.interp(seconds,(wt-wt[0]).total_seconds().to_numpy(),wf.temperature)
    windcol={'wind':'wind_speed_mps','wind_low':'wind_speed_imputation_low_policy_mps','wind_high':'wind_speed_imputation_high_policy_mps'}[record['wind_policy']]
    wi=(seconds//3600).astype(int);speed=wind[windcol].to_numpy()[wi]
    area=float(home['Floor area (m²)']);UA={'Basic':1.8,'Standard':1.2,'Upgraded':.8}[home['Insulation / envelope']]*area
    cap=250000*area;Tin=thermal.indoor_C.to_numpy()
    close('envelope_W',thermal.envelope_W,UA*(outside-Tin),POWER_TOL)
    close('occupant_gain_W',thermal.occupant_gain_W,75*c['awake']+50*c['asleep'],POWER_TOL)
    freezer_indoor='unheated garage' not in home['Other appliance details']
    fixed_gain=power.fridge_W+(power.freezer_W if freezer_indoor else 0)+power.indoor_lighting_W+power.electronics_W+.4*(power.electric_range_W+c['gas_range_input_W'])
    close('fixed_gain_component_identity_W',fixed_gain,c['fixed_sensible_gains_W'],POWER_TOL)
    gain=fixed_gain+record['other_heat_fraction']*power.unassigned_other_W+.8*app[:,0]+.15*app[:,1]+.6*app[:,2]
    close('appliance_gain_W',thermal.appliance_gain_W,gain,POWER_TOL)
    ventilation=1200*(area*2.4)*np.where(speed>=4,2.5,1.5)/3600*(outside-Tin)*thermal.window_open
    close('window_ventilation_W',thermal.window_ventilation_W,ventilation,POWER_TOL)
    net=thermal.envelope_W+thermal.window_ventilation_W+thermal.occupant_gain_W+thermal.appliance_gain_W+thermal.heating_delivered_W-thermal.cooling_delivered_W
    close('independent_heat_balance_W',(thermal.end_indoor_C-thermal.indoor_C)*cap/60,net,HEAT_TOL)
    close('temperature_minute_continuity_C',thermal.indoor_C.to_numpy()[1:],thermal.end_indoor_C.to_numpy()[:-1],2e-9)
    close('fork_initial_temperature_C',thermal.indoor_C.iloc[0],record['thermal_initial_state']['indoor_C'],2e-9)
    close('fork_end_temperature_C',thermal.end_indoor_C.iloc[-1],record['thermal_end_state']['indoor_C'],2e-9)
    assert pd.Timestamp(record['thermal_end_state']['next_timestamp_utc'])==t[-1]+pd.Timedelta(minutes=1)
    close('total_delivered_heat_W',thermal.heating_delivered_W,thermal.gas_delivered_W+thermal.electric_heating_delivered_W,POWER_TOL)
    heat_cop=np.interp(outside,[-24,-15,-2,2,8,15],[1.4,1.8,2.5,2.8,3.4,4])
    cool_cop=np.interp(outside,[18,25,33,35,40],[4.5,4,3.5,3.4,3])
    close('heating_COP',thermal.heating_COP,heat_cop,1e-8);close('cooling_COP',thermal.cooling_COP,cool_cop,1e-8)
    hp='Heat pump' in [home['Primary heating'],home['Backup heating']]
    expected_heat_input=thermal.electric_heating_delivered_W/(heat_cop if hp else 1)
    close('heating_input_W',thermal.heating_electric_W,expected_heat_input,POWER_TOL)
    close('cooling_input_W',thermal.cooling_electric_W,thermal.cooling_delivered_W/cool_cop,POWER_TOL)
    heat_capacity=UA*48
    gas_on=thermal.gas_delivered_W.to_numpy()>0
    close('gas_full_rated_heat_W',thermal.gas_delivered_W,np.where(gas_on,heat_capacity,0),POWER_TOL)
    pump_capacity=UA*26 if hp and 'Natural gas boiler' in [home['Primary heating'],home['Backup heating']] else heat_capacity
    electric_on=thermal.electric_heating_delivered_W.to_numpy()>0
    close('electric_full_rated_heat_W',thermal.electric_heating_delivered_W,np.where(electric_on,pump_capacity,0),POWER_TOL)
    cooling_capacity=UA*12 if home['Cooling']=='Heat pump cooling' else 0
    close('cooling_full_rated_heat_W',thermal.cooling_delivered_W,np.where(thermal.cooling_delivered_W>0,cooling_capacity,0),POWER_TOL)
    if hp and 'Natural gas boiler' in [home['Primary heating'],home['Backup heating']]:
        # Equivalent seconds/hour interpolation axes differ by a few1e-12C at
        # exactly-2C crossings. Independently bound that representation error;
        # within its1e-10C neighborhood use the actual hour-grid driver float
        # and still enforce the inclusive gas threshold without relaxation.
        driver=np.interp((offset+np.arange(n))/60,np.arange(len(wf)),wf.temperature)
        close('weather_axis_representation_C',outside,driver,1e-10)
        branch_temperature=np.where(np.abs(outside+2)<=1e-10,driver,outside)
        assert not np.any(gas_on&(branch_temperature>-2)) and not np.any(electric_on&(branch_temperature<=-2))
    assert not thermal.window_open.to_numpy()[c['morning_window_close'].astype(bool)].any()
    for name in ['heating_electric_W','gas_aux_W','cooling_electric_W']:close(name,thermal[name],power[name],POWER_TOL)
    close('boiler_auxiliary_W',thermal.gas_aux_W,50*(thermal.gas_delivered_W>0),POWER_TOL)
    close('heating_setpoint_C',thermal.heating_setpoint_C,np.where(c['awake']>0,24,21),1e-9)
    for filename,value in record['output_sha256'].items():assert sha(directory/filename)==value
    core=int(record['core_minutes']);e=events
    result={k:record[k] for k in ['run_id','home_id','season','family','seed','mode','clock','other_heat_fraction','wind_policy']}
    result.update(events=len(e),intact=int((e.status=='complete').sum()),curtailed=int((e.status=='curtailed').sum()),
        proposed_appliance_kwh=float(e.proposed_kWh.sum()),delivered_appliance_kwh=float(e.delivered_kWh.sum()),
        gross_kwh=float(power.gross_consumption_W.iloc[:core].sum()/60000),
        net_kwh=float(power.grid_net_W.iloc[:core].sum()/60000),import_kwh=float(power.grid_import_W.iloc[:core].sum()/60000),
        export_kwh=float(power.grid_export_W.iloc[:core].sum()/60000),pv_kwh=float(power.pv_generation_W.iloc[:core].sum()/60000),
        ev_kwh=float(power.private_ev_W.iloc[:core].sum()/60000),other_kwh=float(power.unassigned_other_W.iloc[:core].sum()/60000),
        hvac_kwh=float(power[['heating_electric_W','gas_aux_W','cooling_electric_W']].iloc[:core].to_numpy().sum()/60000),
        minimum_indoor_C=float(thermal.indoor_C.iloc[:core].min()),maximum_indoor_C=float(thermal.indoor_C.iloc[:core].max()))
    for key in ['events','intact','curtailed','proposed_appliance_kwh','delivered_appliance_kwh','gross_kwh','net_kwh',
        'import_kwh','export_kwh','pv_kwh','ev_kwh','other_kwh','hvac_kwh','minimum_indoor_C','maximum_indoor_C']:
        close('summary_'+key,result[key],record[key],ENERGY_TOL)
    return result


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--allow-partial',action='store_true');parser.add_argument('--skip-replay',action='store_true');args=parser.parse_args()
    protocol=json.loads((ROOT/'household-protocol.json').read_text())
    for p,value in protocol['code_sha256'].items():assert sha(ROOT/p)==value,p
    for p,value in protocol['input_sha256'].items():assert sha(ROOT/p)==value,p
    for p,value in protocol.get('cache_sha256',{}).items():assert sha(ROOT/p)==value,p
    manifest=ROOT/'cache-manifest.json'
    if manifest.exists():
        for p,value in json.loads(manifest.read_text())['files'].items():assert sha(ROOT/p)==value,p
    coefficients=json.loads((ROOT/'calibration/coefficients.json').read_text())
    for model in coefficients['models']:
        assert not model['fit_contains_2017'] and max(model['fitting_local_years'])<2017
    for model in json.loads((ROOT/'calibration/warm-proxy/models.json').read_text())['models']:
        assert not model['selected_or_rescaled_using_2017'] and max(model['fit_local_years'])<2017
    rows=json.loads((ROOT/'household-run-summary.json').read_text())['runs']
    if not args.allow_partial:assert len(rows)==216
    checked=[];paired={};history={};groups=defaultdict(list)
    for row in rows:
        try:result=validate_one(row)
        except Exception as exc:raise AssertionError(f"{row['run_id']}: {exc}") from exc
        checked.append(result)
        key=tuple(row[k] for k in ['home_id','season','family','seed','clock','other_heat_fraction','wind_policy'])
        paired.setdefault(key,{})[row['mode']]=sha(ROOT/'runs'/row['run_id']/'requests.json')
        # History is common for each home/season regardless of treatment.
        hk=(row['home_id'],row['season']);value=sha(ROOT/'runs'/row['run_id']/'history-carry.csv')
        if hk in history:assert history[hk]==value,'Treatment-specific prehistory'
        history[hk]=value
        groups[tuple(row[k] for k in ['family','mode','clock','other_heat_fraction','wind_policy'])].append(result)
        if len(checked)%24==0:print('Independently validated',len(checked),'runs',flush=True)
    pairs=sum(1 for values in paired.values() if len(values)==2)
    for values in paired.values():
        if len(values)==2:assert len(set(values.values()))==1
    aggregate=[]
    for key,items in groups.items():
        r=dict(zip(['family','mode','clock','other_heat_fraction','wind_policy'],key));r['runs']=len(items)
        for field in ['events','intact','curtailed','proposed_appliance_kwh','delivered_appliance_kwh','gross_kwh',
            'net_kwh','import_kwh','export_kwh','pv_kwh','ev_kwh','other_kwh','hvac_kwh']:r[field]=sum(x[field] for x in items)
        r['intact_pct']=100*r['intact']/r['events']
        r['appliance_energy_retained_pct']=100*r['delivered_appliance_kwh']/r['proposed_appliance_kwh']
        aggregate.append(r)
    f=pd.DataFrame(aggregate);f.insert(0,'datetime_local','');f.insert(0,'timestamp_utc','')
    f.to_csv(ROOT/'independent-household-aggregate.csv',index=False)
    replay=[]
    if not args.skip_replay:
        # Replay only into a fresh temporary output tree; original runs are never
        # overwritten. Frozen sources/caches are read through temporary symlinks.
        import run_household_pilot as generator
        selected=[r for r in rows if r['home_id']=='SYN-H03' and r['season']=='winter' and r['family']=='whole_cycle'
            and r['seed']==7 and r['clock']=='end_label' and r['other_heat_fraction']==.5 and r['wind_policy']=='wind']
        for r in selected:
            with tempfile.TemporaryDirectory(prefix='synthoria-household-replay-',dir='/private/tmp') as tmp:
                destination=Path(tmp)
                for p in ROOT.iterdir():
                    if p.name!='runs':(destination/p.name).symlink_to(p,target_is_directory=p.is_dir())
                old=generator.ROOT
                try:
                    generator.ROOT=destination
                    job=tuple(r[k] for k in ['home_id','season','family','seed','mode','clock','other_heat_fraction','wind_policy'])
                    again=generator.run_one(job)
                    assert again['output_sha256']==r['output_sha256'],('Replay mismatch',r['run_id'])
                finally:generator.ROOT=old
            replay.append(dict(run_id=r['run_id'],output_csv_hashes_identical=True))
    receipt=dict(status='pass' if len(rows)==216 else 'partial_pass',runs_checked=len(rows),minute_rows_checked=11520*len(rows),
        paired_guidance_request_hashes_checked=pairs,common_history_groups_checked=len(history),
        maximum_discrepancies=dict(errors),recomputed_runs=checked,
        paired_actual_run_replays=replay,validator_sha256=sha(__file__),limitations='Checks establish consistency with frozen pilot inputs, not measured target-household realism or complete source-enduse identification.')
    receipt['numeric_boundary_note']='Independently reconstructed weather differs from the actual hour-index driver by at most the recorded weather_axis_representation_C. Only within1e-10C of-2C is the actual input float used for exact inclusive gas/HP branch validation; physical thresholds are not relaxed.'
    (ROOT/'independent-household-validation.json').write_text(json.dumps(receipt,indent=2,allow_nan=False)+'\n')
    print('PASS',len(rows),'runs;',11520*len(rows),'minute rows; paired requests',pairs,flush=True)


if __name__=='__main__':main()
