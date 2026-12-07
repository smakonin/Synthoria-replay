"""Freeze workbook inputs and cache checked minute sources for the utility run."""
from pathlib import Path
import argparse
import concurrent.futures
import hashlib
import json
import shutil
import sys

import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[2]
CODE=ROOT/'Article/pilot/2026-12-04-households'
CACHE=ROOT/'.private/township-utilities-run/input-cache'
N=1096*1440
HOMES=[f'SYN-H{i:02d}' for i in range(1,57)]
ORIGIN=np.datetime64('2015-01-01T08:00:00')


def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def clocks(a,b):
    t=ORIGIN+np.arange(a,b)*np.timedelta64(1,'m')
    return np.datetime_as_string(t,unit='s',timezone='UTC'),np.char.add(np.char.replace(np.datetime_as_string(t-np.timedelta64(8,'h'),unit='s'),'T',' '),'-08:00')


def freeze_records():
    CACHE.mkdir(parents=True,exist_ok=True)
    frozen=CACHE/'Synthoria Home Inputs.xlsx'
    if not frozen.exists():shutil.copy2(ROOT/'final_dataset/Synthoria Home Inputs.xlsx',frozen)
    try:import openpyxl
    except ModuleNotFoundError:
        sys.path.append('/Users/stephen/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/lib/python3.12/site-packages')
    sys.path.insert(0,str(CODE))
    import generate_household_loads as legacy
    previous=legacy.RELEASE
    legacy.RELEASE=CACHE
    try:records=legacy.inputs()
    finally:legacy.RELEASE=previous
    assert sorted(records)==HOMES
    (CACHE/'records.json').write_text(json.dumps(records,indent=2,default=str)+'\n')
    return records


def matrix(filename,cache_name,dtype):
    source=ROOT/'final_dataset'/filename
    target=CACHE/cache_name
    meta=target.with_suffix('.json')
    source_hash=sha(source)
    if target.exists() and meta.exists() and json.loads(meta.read_text())['source_sha256']==source_hash:
        return
    values=np.lib.format.open_memmap(target,mode='w+',dtype=dtype,shape=(N,56))
    pos=0
    for frame in pd.read_csv(source,chunksize=64000):
        end=pos+len(frame);assert end<=N
        utc,local=clocks(pos,end)
        assert np.array_equal(frame.timestamp_utc.to_numpy(),utc)
        assert np.array_equal(frame.datetime_local.to_numpy(),local)
        assert list(frame.columns[2:])==HOMES
        block=frame[HOMES].to_numpy()
        assert np.isfinite(block).all()
        if dtype=='uint8':assert ((block>=0)&(block<=5)&(block==np.floor(block))).all()
        values[pos:end]=block
        pos=end
    assert pos==N
    values.flush();del values
    meta.write_text(json.dumps({'source':str(source.relative_to(ROOT)),'source_sha256':source_hash,'shape':[N,56],'columns':HOMES,'clock_checked_all_rows':True},indent=2)+'\n')


def extract_native(home):
    target=CACHE/(home+'-gas-source.npz')
    meta=target.with_suffix('.json')
    source=ROOT/f'.private/native-household-run/H{int(home[-2:]):02d}/{home}/minute.csv.gz'
    source_hash=sha(source)
    indoor_hash=json.loads((CACHE/'indoor.json').read_text())['source_sha256']
    inlet_hash=sha(ROOT/'final_dataset/household-cold-water-inlet-daily.csv')
    if target.exists() and meta.exists():
        old=json.loads(meta.read_text())
        if old.get('source_sha256')==source_hash and old.get('indoor_sha256')==indoor_hash and old.get('inlet_sha256')==inlet_hash:return home
    names=['gas_heat_delivered_W','gas_range_input_W','primary_gas_aux_W','supplemental_boiler_pump_W']
    data={k:np.empty(N) for k in names}
    indoor=np.load(CACHE/'indoor.npy',mmap_mode='r')[:,int(home[-2:])-1]
    error=0.;pos=0
    for frame in pd.read_csv(source,usecols=['timestamp_utc','datetime_local','indoor_C']+names,chunksize=64000):
        end=pos+len(frame);assert end<=N
        utc,local=clocks(pos,end)
        actual=frame.timestamp_utc.str.replace(' ','T',regex=False).str.replace('+00:00','Z',regex=False).to_numpy()
        assert np.array_equal(actual,utc) and np.array_equal(frame.datetime_local.to_numpy(),local)
        error=max(error,float(np.max(np.abs(frame.indoor_C.to_numpy()-indoor[pos:end]))))
        for k in names:data[k][pos:end]=frame[k]
        pos=end
    assert pos==N and error<=.0000011,(home,error)
    data['indoor_C']=np.array(indoor)
    data['inlet_C']=np.repeat(pd.read_csv(ROOT/'final_dataset/household-cold-water-inlet-daily.csv').inlet_temperature_c.to_numpy(),1440)
    assert all(a.shape==(N,) and np.isfinite(a).all() for a in data.values())
    np.savez_compressed(target,**data)
    meta.write_text(json.dumps({'home_id':home,'source':str(source.relative_to(ROOT)),'source_sha256':source_hash,'indoor_sha256':indoor_hash,'inlet_sha256':inlet_hash,'all_minute_clocks_checked':True,'maximum_indoor_native_public_difference_C':error,'npz_sha256':sha(target)},indent=2)+'\n')
    return home


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--workers',type=int,default=4);parser.add_argument('--homes',nargs='*');args=parser.parse_args()
    records=freeze_records()
    print('Frozen56homeinputs',sha(CACHE/'Synthoria Home Inputs.xlsx'),flush=True)
    matrix('household-indoor-temperature-minute.csv','indoor.npy','float64')
    matrix('household-occupancy-minute.csv','occupancy.npy','uint8')
    print('Checked public temperature and occupancy matrices',flush=True)
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as pool:
        for home in pool.map(extract_native,args.homes or HOMES):print('Cached',home,flush=True)
