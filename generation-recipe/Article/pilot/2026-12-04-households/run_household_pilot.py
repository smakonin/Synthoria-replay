"""Actual-equipment pilot; calibration, reference history, then paired forks.

The native HLST hourly budget applies to the residual nonthermal appliance
block only. Confirmed thermostat-controlled heating/cooling remains physical
and is never clipped after simulation. Full-meter hourly equality is not imposed.
"""
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
from datetime import timezone,timedelta
import argparse,hashlib,json,sys
from functools import lru_cache
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
LOCAL=timezone(timedelta(hours=-8));START=pd.Timestamp('2015-01-01T08:00:00Z')
COUNT=1578240
CASES={'winter':pd.Timestamp('2017-02-13T08:00:00Z'),'summer':pd.Timestamp('2017-07-03T08:00:00Z')}
CORE=7*1440;FOLLOW=8*1440;SEEDS=[7,17];SCENARIO_SEED=20261204
FAMILIES=['fixed_window','phase_refiner','whole_cycle']
MODE_NAMES=['hourly_guided_appliances','guide_free']


def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def js(p,d):p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(d,indent=2,allow_nan=False)+'\n')
def csv(p,frame,times):
    p.parent.mkdir(parents=True,exist_ok=True);frame=frame.copy()
    if times is None:utc=['']*len(frame);local=utc
    else:
        t=pd.DatetimeIndex(times);utc=t.strftime('%Y-%m-%dT%H:%M:%SZ');local=t.tz_convert(LOCAL).strftime('%Y-%m-%d %H:%M:%S-08:00')
    frame.insert(0,'datetime_local',local);frame.insert(0,'timestamp_utc',utc);frame.to_csv(p,index=False,float_format='%.12g')
def index():return pd.date_range(START,periods=COUNT,freq='min')
@lru_cache(maxsize=1)
def data():return json.loads((ROOT/'inputs-audit-households.json').read_text())


@lru_cache(maxsize=1)
def banks():
    sys.path.insert(0,str(ROOT/'code'))
    from synth_gen_tool.cycle_bank import load_cycle_bank
    result={}
    for family in FAMILIES:
        with np.load(ROOT/'inputs'/f'{family}.npz',allow_pickle=False) as z:
            if 'offsets' in z:result[family]=load_cycle_bank(z,['washer','dryer','dishwasher'],['fridge','washer','dryer','dishwasher'],{})
            else:result[family]={n:[x for x in z['watts'][z['labels']==i,0]] for i,n in enumerate(['fridge','washer','dryer','dishwasher']) if i}
    return result


@lru_cache(maxsize=1)
def weather():
    temp=pd.read_csv(ROOT/'weather/castlegar-hourly-2015-2017.csv')
    wind=pd.read_csv(ROOT/'weather/castlegar-wind-hourly.csv')
    return dict(outside=np.interp(np.arange(COUNT)/60,np.arange(len(temp)),temp.temperature),
        wind=np.repeat(wind.wind_speed_mps.to_numpy(),60),
        wind_low=np.repeat(wind.wind_speed_imputation_low_policy_mps.to_numpy(),60),
        wind_high=np.repeat(wind.wind_speed_imputation_high_policy_mps.to_numpy(),60),
        wind_imputed=np.repeat(wind.wind_is_imputed.to_numpy(),60),
        temperature_imputed=np.repeat(temp.temperature_is_imputed.to_numpy(),60))


def prepare_one(home_id):
    from composite_inputs import fixed_loads,frequency,HOMES,baseline_home,warm_proxy
    from routines import resident_states
    times=index();home=HOMES[home_id];states=resident_states(home_id,times,SCENARIO_SEED)
    ev=pd.read_csv(ROOT/'ev/outlander-minute-proxy.csv').power_w.to_numpy()
    fixed,gains,ev_rows=fixed_loads(home,times,states,SCENARIO_SEED,ev_profile=ev)
    base=baseline_home(home);base_id=base['Synthoria home ID']
    bs=banks()['whole_cycle'];nf,nd=frequency(base)
    expected_app=(nf*np.mean([w.sum(dtype=float)/3600000 for w in bs['washer']])+nf*np.mean([w.sum(dtype=float)/3600000 for w in bs['dryer']])+nd*np.mean([w.sum(dtype=float)/3600000 for w in bs['dishwasher']]))*1000/168
    if home_id==base_id:
        training=times<pd.Timestamp('2017-01-01T08:00Z')
        expected_fixed=float(fixed.loc[training,['fridge_W','freezer_W','indoor_lighting_W','electronics_W','electric_range_W']].to_numpy().sum()/training.sum())
        normalizer=float((.7+.3*states['awake'][training]/(home['Adults']+home['Children'])).mean())
        baseline_meta=dict(reference_fixed_expected_W=expected_fixed,reference_appliances_expected_W=expected_app,occupancy_normalizer=normalizer)
        js(ROOT/'cache'/f'{home_id}-reference.json',baseline_meta)
    else:baseline_meta=json.loads((ROOT/'cache'/f'{base_id}-reference.json').read_text())
    ratio=np.sqrt((home['Adults']+home['Children'])/(base['Adults']+base['Children']))
    shape=(.7+.3*states['awake']/(home['Adults']+home['Children']))/baseline_meta['occupancy_normalizer']
    payload={**{k:np.asarray(v) for k,v in states.items()},
        **{k:fixed[k].to_numpy() for k in fixed},'fixed_sensible_gains_W':gains}
    for clock in ['end_label','start_label']:
        proxy=warm_proxy(base,times,clock)
        other=np.maximum(proxy-baseline_meta['reference_fixed_expected_W']-expected_app,0)*ratio*shape
        # Same common reference expected appliance contribution for all banks;
        # short windows are not compensated by fitting a larger background.
        payload['other_'+clock]=other
        payload['guide_block_'+clock]=other+expected_app*ratio
    temporary=ROOT/'cache'/f'.{home_id}-inputs-new.npz'
    np.savez_compressed(temporary,**payload)
    temporary.replace(ROOT/'cache'/f'{home_id}-inputs.npz')
    js(ROOT/'cache'/f'{home_id}-metadata.json',dict(home_id=home_id,reference_home=base_id,**baseline_meta,
        reference_expected_appliance_W=expected_app,variant_person_ratio=ratio,
        electrical_fixed_components=list(fixed.columns),ev_sessions=ev_rows,
        known_limitation='Warm-day total is a nonthermal proxy, not observed end-use identification; actual thermal model is added separately; no calibration to 2017 meter outcomes.'))
    print('Prepared actual equipment/routines:',home_id,flush=True)
    return home_id


def prepare():
    from composite_inputs import ASSUMPTIONS
    (ROOT/'inputs').mkdir(exist_ok=True);(ROOT/'cache').mkdir(exist_ok=True)
    for family in FAMILIES:
        import shutil
        shutil.copy2(ROOT.parent/'2026-12-04/inputs'/f'{family}.npz',ROOT/'inputs'/f'{family}.npz')
    ids=list(data()['homes']);base=[h for h in ids if int(h[-2:])<=28];variants=[h for h in ids if h not in base]
    for group in [base,variants]:
        with ProcessPoolExecutor(max_workers=3) as pool:list(pool.map(prepare_one,group))
    js(ROOT/'ancillary-load-assumptions.json',ASSUMPTIONS)
    print('Prepared all six households. No final_dataset files changed.',flush=True)


@lru_cache(maxsize=1)
def state_inputs(home_id):
    z=np.load(ROOT/'cache'/f'{home_id}-inputs.npz')
    return {k:z[k] for k in z.files}


def run_thermal(home,times,w,states,gains,initial=None,wind_policy='wind'):
    from household_thermal import simulate
    return simulate(home,times,w['outside'],states['awake'],states['asleep'],gains,initial,
        wind_m_s=w[wind_policy],morning_window_close=states['morning_window_close'])


def warmup_one(home_id):
    from appliance_schedule import plan,manual_render
    home=data()['homes'][home_id]['values'];t=index();x=state_inputs(home_id);w=weather();ref=banks()['whole_cycle']
    proposals=plan(home,t,x,7,ref)
    app=manual_render(proposals,ref,t)
    if isinstance(app,dict):app=app['power_W']
    gains=x['fixed_sensible_gains_W']+.5*x['other_end_label']+.8*app[:,0]+.15*app[:,1]+.6*app[:,2]
    initial=None;first=0;states={}
    for season,end in CASES.items():
        last=int((end-START).total_seconds()/60)
        frame,initial=run_thermal(home,t[first:last],{k:v[first:last] for k,v in w.items()},
            {k:x[k][first:last] for k in ['awake','asleep','morning_window_close']},gains[first:last],initial)
        assert frame.indoor_C.iloc[0]==(21 if first==0 else states[list(states)[-1]]['indoor_C'])
        assert not frame.window_ventilation_missing_inputs.any()
        states[season]=initial;first=last
        print('Continuous reference state:',home_id,season,flush=True)
    # Only events already begun before a treatment fork (and their linked dryer)
    # continue as common history in each conditional treatment.
    js(ROOT/'cache'/f'{home_id}-reference-events.json',proposals)
    js(ROOT/'cache'/f'{home_id}-states.json',states)
    return home_id


def warmup():
    with ProcessPoolExecutor(max_workers=3) as pool:list(pool.map(warmup_one,data()['homes']))


def freeze():
    if (ROOT/'household-protocol.json').exists():raise RuntimeError('Protocol already frozen.')
    code=['run_household_pilot.py','composite_inputs.py','household_thermal.py','routines.py','appliance_schedule.py','refrigeration/refrigeration.py',
        'code/synth_gen_tool/__init__.py','code/synth_gen_tool/household.py','code/synth_gen_tool/events.py','code/synth_gen_tool/cycle_bank.py']
    inputs=['inputs-audit-households.json','calibration/warm-proxy/models.json','calibration/coefficients.json',
        'weather/castlegar-hourly-2015-2017.csv','weather/castlegar-wind-hourly.csv','ev/outlander-minute-proxy.csv',
        *['inputs/'+f+'.npz' for f in FAMILIES]]
    cache={str(p.relative_to(ROOT)):digest(p) for p in sorted((ROOT/'cache').glob('*')) if p.is_file() and not p.name.startswith('.')}
    js(ROOT/'cache-manifest.json',dict(files=cache))
    inputs+=['cache-manifest.json']+[str(p.relative_to(ROOT)) for p in sorted((ROOT/'refrigeration').rglob('*')) if p.is_file() and p.suffix in ['.json','.npz']]
    js(ROOT/'household-protocol.json',dict(date='2026-12-04',status='frozen before paired household outcomes',
        homes=list(data()['homes']),workbook_sha256=data()['source']['sha256'],
        cases={k:str(v) for k,v in CASES.items()},core_minutes=CORE,followthrough_minutes=FOLLOW-CORE,
        native_appliance_seconds=1,export_seconds=60,thermal_seconds=60,seeds=SEEDS,scenario_seed=SCENARIO_SEED,
        code_sha256={p:digest(ROOT/p) for p in code},input_sha256={p:digest(ROOT/p) for p in inputs},cache_sha256=cache,
        primary_runs=144,sensitivity_runs=72,
        modes='Native HLST finite hourly budget versus guide-free for residual nonthermal appliance block. Physical HVAC and fixed loads remain outside that budget; full-house hourly equality is not imposed.',
        guide='Calibrated warm-day proxy residual plus common baseline expected weekly appliance power; no 2017 measured target used in generation; all candidate banks share the same other-demand calibration.',
        calibration='Aggregate source models:2015train/2016select/refit2015+16/2017heldout; distinct warm-day proxy avoids knowingly adding modeled heating to a winter-inclusive total-demand intercept.',
        prehistory='Continuous confirmed thermal/routine reference history from21C on2015-01-01; whole-cycle bankseed7; each evaluation week forks from this common history, rather than restarting indoor temperature.',
        gates=['zero unauthorized equipment channels','adultawake start/transfer for every proposed event','complete washer-before-dryer sequence',
            'zero same-appliance overlap','complete free-mode events including24hfollowthrough','native-to-minute energy conservation',
            'gross=sumpositiveconsumption; signedgrid=gross-PV; import/exportnonnegative','thermalequation/statecontinuity andconfirmedratings',
            'no same-hour observed2017 HUE target feedback','same requests/waveIDs across guidance modes',
            'for a cycle-preserving guidance choice, zero curtailed cycles required'],
        sensitivity='Whole-cycle,seed7: alternateHUElabelposition; other-unassignedindoorheatfraction0/1; imputed-windbranchlow/high. Each is a conditional week fork from the same primary carried state, not a new full-calendar history.',
        limitations=['Appliance frequencies and ancillary wattages/tripenergies are recorded pilot assumptions, not workbookassigned ratings.',
            'HUEhourlytotals cannot identify all enduses; warmdayproxy retains residual source heat/occupancy differences.',
            'Townshipretrofit/thermostat/routines/climate/DER differ from donor; direct pointwiseHUEfit is not a targetscenario validation.',
            'The frozen workbook snapshot excludes later live edits; use one version throughout this experiment.']))


def run_one(job):
    from appliance_schedule import plan,render,manual_render
    home_id,season,family,seed,mode,clock,heat_fraction,wind_policy=job
    home=data()['homes'][home_id]['values'];start=CASES[season]
    t=pd.date_range(start,periods=FOLLOW,freq='min');a=int((start-START).total_seconds()/60);b=a+FOLLOW
    full=state_inputs(home_id);x={k:v[a:b] for k,v in full.items()};del full
    w={k:v[a:b] for k,v in weather().items()};bankset=banks();reference=bankset['whole_cycle']
    proposals=plan(home,t,x,seed,reference,request_minutes=CORE)
    historical=json.loads((ROOT/'cache'/f'{home_id}-reference-events.json').read_text())
    historical=[r for r in historical if r.get('start_s') is not None]
    offset=a*60;old_ids={r['event_id'] for r in historical if r['start_s']<offset}
    carries=[dict(r,start_s=r['start_s']-offset) for r in historical if
        (r['start_s']<offset and r['start_s']+len(reference[r['channel']][r['source_index']])>offset)
        or (r.get('partner_event_id') in old_ids and r['start_s']>=offset and r['start_s']<offset+FOLLOW*60)]
    for name in ['washer','dryer','dishwasher']:
        intervals=sorted([(r['start_s'],r['start_s']+len(reference[name][r['source_index']])) for r in carries if r['channel']==name]+
            [(r['start_s'],r['start_s']+len(bankset[family][name][r['source_index']])) for r in proposals if r['channel']==name and r.get('start_s') is not None])
        assert all(x[1]<=y[0] for x,y in zip(intervals,intervals[1:])),(home_id,name,'carry/new overlap')
    carry=manual_render(carries,reference,t)
    if isinstance(carry,dict):carry=carry['power_W']
    runid=f'{home_id}-{season}-{family}-s{seed}-{mode}-{clock}-g{heat_fraction}-{wind_policy}'
    dest=ROOT/'runs'/runid;dest.mkdir(parents=True,exist_ok=True)
    guide=(x['guide_block_'+clock].reshape(-1,60).mean(axis=1)-carry.reshape(-1,60,3).sum(axis=(1,2))/60)/1000
    guide=np.maximum(0,guide)
    generated=render(proposals,bankset[family],t,'guided' if mode=='hourly_guided_appliances' else 'guide_free',
        guide_kwh=guide,ledger_path=dest/'events.csv')
    assert generated['unplaceable']==0,(runid,'unplaceable activity requests')
    app=generated['power_W']+carry
    background=generated['background_W'] if mode=='hourly_guided_appliances' else x['other_'+clock]
    gains=x['fixed_sensible_gains_W']+heat_fraction*background+.8*app[:,0]+.15*app[:,1]+.6*app[:,2]
    initial=json.loads((ROOT/'cache'/f'{home_id}-states.json').read_text())[season]
    thermal,endstate=run_thermal(home,t,w,x,gains,initial,wind_policy)
    p=pd.DataFrame({k:x[k] for k in ['fridge_W','freezer_W','indoor_lighting_W','electronics_W','electric_range_W','private_ev_W','pv_generation_W']})
    for j,n in enumerate(['washer','dryer','dishwasher']):p[n+'_W']=app[:,j]
    p['unassigned_other_W']=background
    for name in ['heating_electric_W','gas_aux_W','cooling_electric_W']:p[name]=thermal[name].to_numpy()
    consumption=[c for c in p if c!='pv_generation_W'];p['gross_consumption_W']=p[consumption].sum(axis=1)
    p['grid_net_W']=p.gross_consumption_W-p.pv_generation_W
    p['grid_import_W']=np.maximum(p.grid_net_W,0);p['grid_export_W']=np.maximum(-p.grid_net_W,0)
    assert np.isfinite(p.to_numpy()).all() and (p[consumption]>=0).all().all()
    assert (p.private_ev_W<=float(home['Home charging (kW)'])*1000+1e-6).all()
    assert home['Dishwasher']=='Yes' or not p.dishwasher_W.any()
    assert (thermal.indoor_C.iloc[0]==initial['indoor_C']) and not thermal.window_ventilation_missing_inputs.any()
    events=pd.DataFrame(generated['events']);eligible=events[events.channel.isin(['washer','dryer','dishwasher'])]
    summary=dict(run_id=runid,home_id=home_id,season=season,family=family,seed=seed,mode=mode,clock=clock,
        other_heat_fraction=heat_fraction,wind_policy=wind_policy,start=str(start),core_minutes=CORE,
        events=len(eligible),intact=int((eligible.status=='complete').sum()),curtailed=int((eligible.status=='curtailed').sum()),
        proposed_appliance_kwh=float(eligible.proposed_kWh.sum()),delivered_appliance_kwh=float(eligible.delivered_kWh.sum()),
        gross_kwh=float(p.gross_consumption_W.iloc[:CORE].sum()/60000),net_kwh=float(p.grid_net_W.iloc[:CORE].sum()/60000),
        import_kwh=float(p.grid_import_W.iloc[:CORE].sum()/60000),export_kwh=float(p.grid_export_W.iloc[:CORE].sum()/60000),
        pv_kwh=float(p.pv_generation_W.iloc[:CORE].sum()/60000),ev_kwh=float(p.private_ev_W.iloc[:CORE].sum()/60000),
        other_kwh=float(p.unassigned_other_W.iloc[:CORE].sum()/60000),
        hvac_kwh=float(p[['heating_electric_W','gas_aux_W','cooling_electric_W']].iloc[:CORE].to_numpy().sum()/60000),
        minimum_indoor_C=float(thermal.indoor_C.iloc[:CORE].min()),maximum_indoor_C=float(thermal.indoor_C.iloc[:CORE].max()),
        heating_minutes=int(thermal.heating_on.iloc[:CORE].sum()),cooling_minutes=int(thermal.cooling_on.iloc[:CORE].sum()),
        window_minutes=int(thermal.window_open.iloc[:CORE].sum()),thermal_initial_state=initial,thermal_end_state=endstate)
    csv(dest/'power-minute.csv',p,t);csv(dest/'thermal-minute.csv',thermal.reset_index(drop=True),t)
    csv(dest/'history-carry.csv',pd.DataFrame(carry,columns=['washer_W','dryer_W','dishwasher_W']),t)
    js(dest/'requests.json',proposals);js(dest/'history-carry-events.json',carries)
    # Native helper writes normalized event ledger. Hashes pin the actual outputs.
    summary['output_sha256']={q.name:digest(q) for q in dest.glob('*.csv')}
    js(dest/'run.json',summary)
    print('Finished',runid,'intact',summary['intact'],'/',summary['events'],flush=True)
    return summary


def jobs():
    out=[]
    for h in data()['homes']:
        for season in CASES:
            for f in FAMILIES:
                for seed in SEEDS:
                    for mode in MODE_NAMES:out.append((h,season,f,seed,mode,'end_label',.5,'wind'))
            for mode in MODE_NAMES:out.append((h,season,'whole_cycle',7,mode,'start_label',.5,'wind'))
            for fraction in [0.,1.]:out.append((h,season,'whole_cycle',7,'guide_free','end_label',fraction,'wind'))
            for wind in ['wind_low','wind_high']:out.append((h,season,'whole_cycle',7,'guide_free','end_label',.5,wind))
    return out


def run():
    protocol=json.loads((ROOT/'household-protocol.json').read_text())
    for p,h in protocol['code_sha256'].items():assert digest(ROOT/p)==h,p
    for p,h in protocol['input_sha256'].items():assert digest(ROOT/p)==h,p
    for p,h in protocol['cache_sha256'].items():assert digest(ROOT/p)==h,p
    with ProcessPoolExecutor(max_workers=3) as pool:results=list(pool.map(run_one,jobs()))
    flat=[{k:v for k,v in r.items() if k not in ['thermal_initial_state','thermal_end_state','output_sha256']} for r in results]
    csv(ROOT/'household-run-summary.csv',pd.DataFrame(flat),pd.to_datetime([r['start'] for r in results],utc=True))
    js(ROOT/'household-run-summary.json',dict(runs=results))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['prepare','freeze','warmup','run'])
    {'prepare':prepare,'freeze':freeze,'warmup':warmup,'run':run}[p.parse_args().action]()
