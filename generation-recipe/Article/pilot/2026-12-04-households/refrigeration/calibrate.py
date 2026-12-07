"""Fit and choose bounded native-minute refrigeration models from real sources."""
from pathlib import Path
import argparse
import hashlib
import json
import shutil
import numpy as np
import pandas as pd
from scipy.stats import wasserstein_distance
from refrigeration import draw

ROOT=Path(__file__).resolve().parent
AMPDS=Path('/Volumes/ai/datasets/AMPds.v2')
TRACEBASE=Path('/Volumes/ai/datasets/Tracebase')
SEEDS=[7,17,27,37,47]


def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def save(name,value):(ROOT/name).write_text(json.dumps(value,indent=2,ensure_ascii=False,allow_nan=False)+'\n')


def prepare():
    if (ROOT/'protocol.json').exists():raise ValueError('Frozen protocol exists; do not overwrite.')
    with pd.HDFStore(AMPDS/'AMPds.h5','r') as store:
        metadata=store.get_node('/building1')._v_attrs.metadata
    appliances=metadata['appliances']
    assert next(x for x in appliances if x['original_name']=='FGE')['description']=='Fridge'
    assert next(x for x in appliances if x['original_name']=='FRE')['description']=='Forced Air Furnace Fan and Thermostat'
    assert not any('freezer' in str(x).lower() for x in appliances)
    files=sorted((TRACEBASE/'complete/freezer').glob('*.csv'),key=lambda p:p.name.split('_')[-1])
    assert len(files)==9
    sources=dict(ampds_power=dict(path=str(AMPDS/'Electricity_P.csv'),sha256=sha(AMPDS/'Electricity_P.csv')),
        ampds_metadata=dict(path=str(AMPDS/'AMPds.h5'),sha256=sha(AMPDS/'AMPds.h5'),appliances=appliances),
        tracebase_readme=dict(path=str(TRACEBASE/'README.txt'),sha256=sha(TRACEBASE/'README.txt')),
        freezer_files=[dict(path=str(p),sha256=sha(p),split='train' if i<6 else 'validation') for i,p in enumerate(files)])
    shutil.copy2(TRACEBASE/'README.txt',ROOT/'tracebase-source-README.txt')
    save('protocol.json',dict(schema_version=1,status='frozen before heldout model comparison',date='2026-12-04',sources=sources,
        fridge=dict(channel='FGE',train_half_open_utc=['2013-02-01T08:00Z','2013-02-22T08:00Z'],validation_half_open_utc=['2013-02-22T08:00Z','2013-03-01T08:00Z']),
        freezer=dict(channel='Tracebase complete/freezer, deviceD36601',label='Measured generic freezer proxy; chest form factor is unconfirmed',
            preprocessing='Average duplicate second timestamps; interpolate only interior missing runs of at most10seconds. A minute is valid only when all60seconds are available after that bounded fill. Never cross source-day boundaries or unknown minutes when extracting cycles.'),
        threshold_w=50.,threshold_inclusive=True,candidates=['two_state_control','empirical_complete_cycle'],seeds=SEEDS,
        fitting='Complete off+on cycles only, excluding censored first/last runs of every contiguous valid segment. The control uses train means for on/off minutes and mean train power in each state, rounded to whole minutes for durations.',
        comparison='Same-source chronological heldout development comparison, not independent physical-home validation. Compare five synthetic replications with heldout mean energy, duty, on/off duration distributions and per-minute power.',
        score='Unweighted mean of relative mean-power bias, duty error/training duty, on-duration Wasserstein/training median on-duration, off-duration Wasserstein/training median off-duration, and power Wasserstein/training mean power.',
        selection='Select empirical only if its mean five-seed score is at least5% below control; otherwise retain simpler control. Freeze device choices before household generation.',
        script_sha256=sha(__file__),generator_sha256=sha(ROOT/'refrigeration.py'),
        limits=['One AMPds refrigerator and one Tracebase freezer are proxy populations, not evidence for56-home appliance diversity.',
            'No dependence on room temperature, season, door openings or home-specific rated-power differences is inferred.',
            'The freezer is not AMPds FRE, which is a furnace. The freezer form factor and Canadian equipment applicability remain explicit proxy assumptions.',
            'Output is minute-native and does not claim realistic1Hz switching.']))
    print('Frozen protocol; AMPdsFGEfridge and measuredTracebasefreezer; ninefiles split6/3.')


def cycles(values):
    values=np.asarray(values,float);valid=np.isfinite(values)
    boundaries=np.flatnonzero(np.r_[True,valid[1:]!=valid[:-1],True])
    pairs=[];on=[];off=[]
    for a,b in zip(boundaries[:-1],boundaries[1:]):
        if not valid[a]:continue
        x=values[a:b];state=x>=50
        starts=np.flatnonzero(np.r_[True,state[1:]!=state[:-1],True])
        complete=[]
        for j in range(1,len(starts)-2):
            lo,hi=starts[j],starts[j+1];hot=bool(state[lo])
            complete.append((hot,x[lo:hi].copy()))
            (on if hot else off).append(hi-lo)
        for (hot,left),(next_hot,right) in zip(complete[:-1],complete[1:]):
            if not hot and next_hot:pairs.append(np.r_[left,right].astype(np.float32))
    return pairs,np.asarray(on),np.asarray(off)


def metrics(values):
    finite=np.asarray(values)[np.isfinite(values)]
    _,on,off=cycles(values)
    if not len(on) or not len(off):raise ValueError('Insufficient complete compressor runs.')
    return dict(mean_w=float(finite.mean()),duty=float((finite>=50).mean()),
        daily_kwh_equivalent=float(finite.mean()*24/1000),
        on_median_minutes=float(np.median(on)),off_median_minutes=float(np.median(off)),
        on_minutes=on,off_minutes=off,watts=finite)


def tracebase_minutes(path):
    raw=pd.read_csv(path,sep=';',header=None,names=['time','watts','watts8'],usecols=[0,1])
    t=pd.to_datetime(raw.time,format='%d/%m/%Y %H:%M:%S')
    power=pd.to_numeric(raw.watts).to_numpy(float)
    assert np.isfinite(power).all() and (power>=0).all()
    x=pd.Series(power,index=t).groupby(level=0).mean()
    day=pd.Timestamp(path.name.split('_')[-1].replace('.csv','').replace('.','-'))
    grid=pd.date_range(day,periods=86400,freq='s');x=x.reindex(grid)
    observed=x.notna().to_numpy();where=np.arange(len(x))
    before=np.maximum.accumulate(np.where(observed,where,-1000000))
    after=np.minimum.accumulate(np.where(observed,where,1000000)[::-1])[::-1]
    eligible=observed|((after-before<=11)&(before>=0)&(after<len(x)))
    filled=x.interpolate(method='linear',limit_area='inside').to_numpy()
    filled[~eligible]=np.nan
    matrix=filled.reshape(1440,60);minute=matrix.mean(axis=1)
    return minute,dict(file=path.name,rows=len(raw),unique_seconds=len(raw.groupby('time')),
        observed_seconds=int(observed.sum()),short_gap_seconds_filled=int((eligible&~observed).sum()),valid_minutes=int(np.isfinite(minute).sum()))


def score(generated,reference,training):
    d=dict(relative_energy_bias=abs(generated['mean_w']-reference['mean_w'])/reference['mean_w'],
        relative_duty_error=abs(generated['duty']-reference['duty'])/training['duty'],
        normalized_on_duration_w1=float(wasserstein_distance(generated['on_minutes'],reference['on_minutes']))/training['on_median_minutes'],
        normalized_off_duration_w1=float(wasserstein_distance(generated['off_minutes'],reference['off_minutes']))/training['off_median_minutes'],
        normalized_power_w1=float(wasserstein_distance(generated['watts'],reference['watts']))/training['mean_w'])
    return dict(metrics=d,score=float(np.mean(list(d.values()))))


def fit():
    protocol=json.loads((ROOT/'protocol.json').read_text());assert sha(__file__)==protocol['script_sha256']
    assert sha(ROOT/'refrigeration.py')==protocol['generator_sha256']
    source=protocol['sources'];assert sha(source['ampds_power']['path'])==source['ampds_power']['sha256']
    frame=pd.read_csv(source['ampds_power']['path'],usecols=['UNIX_TS','FGE'])
    t=pd.to_datetime(frame.UNIX_TS,unit='s',utc=True)
    def cut(lo,hi):
        choose=(t>=pd.Timestamp(lo))&(t<pd.Timestamp(hi));ts=t[choose]
        assert np.all(np.diff(pd.DatetimeIndex(ts).asi8)==60000000000)
        out=frame.loc[choose,'FGE'].to_numpy(float);assert np.isfinite(out).all() and (out>=0).all();return out
    train_fridge=cut(*protocol['fridge']['train_half_open_utc']);test_fridge=cut(*protocol['fridge']['validation_half_open_utc'])
    assert len(train_fridge)==30240 and len(test_fridge)==10080
    freezer={'train':[],'validation':[]};quality=[]
    for meta in source['freezer_files']:
        path=Path(meta['path']);assert sha(path)==meta['sha256']
        minute,q=tracebase_minutes(path);q['split']=meta['split'];quality.append(q)
        #NaNseparator prevents accidental joining across source days or month gaps.
        freezer[meta['split']].extend([minute,np.array([np.nan])])
    train_freezer=np.concatenate(freezer['train']);test_freezer=np.concatenate(freezer['validation'])
    save('freezer-source-quality.json',quality)
    parameters={};comparison={}
    for device,training,validation,horizon in [('fridge',train_fridge,test_fridge,10080),('freezer',train_freezer,test_freezer,4320)]:
        library,on,off=cycles(training);assert len(library)>10
        stats=metrics(training);reference=metrics(validation)
        active=training[np.isfinite(training)&(training>=50)];idle=training[np.isfinite(training)&(training<50)]
        control=dict(on_minutes=float(np.mean(on)),off_minutes=float(np.mean(off)),on_w=float(active.mean()),off_w=float(idle.mean()))
        offset=np.cumsum([0]+[len(x) for x in library],dtype=np.int64)
        path=ROOT/(device+'-cycles.npz')
        with path.open('wb') as f:np.savez_compressed(f,watts=np.concatenate(library),offsets=offset,sample_period_seconds=60)
        arms={}
        for model in ['two_state_control','empirical_complete_cycle']:
            evaluations=[]
            for seed in SEEDS:
                g=metrics(draw(library,horizon,seed,model,control));evaluations.append(dict(seed=seed,**score(g,reference,stats),mean_w=g['mean_w'],duty=g['duty']))
            arms[model]=dict(evaluations=evaluations,mean_score=float(np.mean([e['score'] for e in evaluations])))
        chosen='empirical_complete_cycle' if arms['empirical_complete_cycle']['mean_score']<=.95*arms['two_state_control']['mean_score'] else 'two_state_control'
        slim=lambda m:{k:v for k,v in m.items() if k not in ['on_minutes','off_minutes','watts']}
        parameters[device]=dict(selected_model=chosen,control=control,library_file=path.name,library_sha256=sha(path),
            library_cycles=len(library),training=slim(stats),heldout_development=slim(reference),
            on_minutes_distribution=on.tolist(),off_minutes_distribution=off.tolist(),
            assumption='Single measured AMPds refrigerator' if device=='fridge' else 'Single measured generic Tracebase freezer used as a chest-freezer proxy; form factor unconfirmed')
        comparison[device]=arms
    save('parameters.json',parameters);save('model-comparison.json',comparison)
    print(json.dumps({d:dict(selected=p['selected_model'],cycles=p['library_cycles'],train=p['training'],heldout=p['heldout_development']) for d,p in parameters.items()},indent=2))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['prepare','fit'])
    {'prepare':prepare,'fit':fit}[p.parse_args().action]()
