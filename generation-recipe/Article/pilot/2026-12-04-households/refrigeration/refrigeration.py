"""Seeded minute-native refrigeration; absolute2015anchor preserves query replay."""
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import re
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parent
START=pd.Timestamp('2015-01-01T08:00:00Z')
END=pd.Timestamp('2018-01-01T08:00:00Z')
MINUTES=1578240


def _seed(seed,home,device,index):
    key=f'{int(seed)}|{home}|{device}|{index}'.encode()
    return int.from_bytes(hashlib.sha256(key).digest()[:16],'little')


def draw(library,length,seed,model,control):
    """Draw an equilibrium-phase timeline using only a fitted training library."""
    rng=np.random.default_rng(seed)
    if model=='two_state_control':
        on=max(1,int(round(control['on_minutes'])))
        off=max(1,int(round(control['off_minutes'])))
        cycles=[np.r_[np.full(off,control['off_w']),np.full(on,control['on_w'])]]
    elif model=='empirical_complete_cycle':cycles=library
    else:raise ValueError('Unknown fitted refrigeration model.')
    sizes=np.array([len(x) for x in cycles],dtype=int)
    first=int(rng.choice(len(cycles),p=sizes/sizes.sum()))
    phase=int(rng.integers(sizes[first]))
    output=np.empty(length,dtype=np.float32);position=0
    wave=cycles[first][phase:]
    while position<length:
        keep=min(len(wave),length-position)
        output[position:position+keep]=wave[:keep]
        position+=keep
        if position<length:wave=cycles[int(rng.integers(len(cycles)))]
    return output


@lru_cache(maxsize=24)
def _timeline(home,device,index,seed):
    params=json.loads((ROOT/'parameters.json').read_text())[device]
    library_path=ROOT/params['library_file']
    if hashlib.sha256(library_path.read_bytes()).hexdigest()!=params['library_sha256']:
        raise ValueError('Fitted refrigeration library hash differs.')
    with np.load(library_path,allow_pickle=False) as z:
        cycles=[z['watts'][a:b] for a,b in zip(z['offsets'][:-1],z['offsets'][1:])]
        series=draw(cycles,MINUTES,_seed(seed,home,device,index),params['selected_model'],params['control'])
    series.flags.writeable=False
    return series


def refrigeration(home_record,timesUTC,seed):
    """Return dict(fridge_W,freezer_W), one finite nonnegative value per minute.

    Identical absolute times reproduce the same device readings regardless of
    chunk/query order. Multiple installed units draw independent streams from
    the same measured-device distribution; no rated-power scaling is invented.
    """
    if int(seed)!=seed or seed<0:raise ValueError('Seed must be a nonnegative integer.')
    times=pd.DatetimeIndex(timesUTC)
    if times.tz is None or not len(times):raise ValueError('Need nonempty timezone-aware minute timestamps.')
    times=times.tz_convert('UTC').as_unit('ns')
    index=(times.asi8-START.value)//60000000000
    if (times.asi8-START.value).__mod__(60000000000).any() or (index<0).any() or (index>=MINUTES).any():
        raise ValueError('Times must be minute-aligned within the fixed-PST2015–2017release calendar.')
    if not np.all(np.diff(times.asi8)==60000000000):raise ValueError('Need consecutive minute timestamps.')
    fridge_count=int(home_record['Fridges'])
    if fridge_count<0 or fridge_count!=float(home_record['Fridges']):raise ValueError('Fridges must be a nonnegative count.')
    match=re.search(r'Chest freezer:\s*(\d+)',str(home_record.get('Other appliance details','')))
    if match is None:raise ValueError('Need the explicit chest-freezer inventory from Other appliance details.')
    freezer_count=int(match.group(1));home=str(home_record['Synthoria home ID'])
    result={}
    for device,count,column in [('fridge',fridge_count,'fridge_W'),('freezer',freezer_count,'freezer_W')]:
        values=np.zeros(len(times),dtype=float)
        for number in range(count):values+=_timeline(home,device,number,int(seed))[index]
        result[column]=values
    return result


def clear_cache():
    _timeline.cache_clear()
