"""Replay seven chronological network days and reconstruct the seven facility HDF groups."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from test_product import ROOT,RELEASE,digest


def network(out,archive):
    n=7*1440
    from subprocess import run
    solver=ROOT/'Substation/minute_power_flow.cpp'
    run(['c++','-O3','-std=c++17',str(solver),'-o',str(out/'engine')],check=True)
    run([sys.executable,str(ROOT/'Substation/prepare_minute_network.py'),str(out/'NETWORK.txt'),'--rating-spec',str(out/'ratings.txt')],check=True)
    size=n*(59+4)*8
    with (archive/'LOADS.bin').open('rb') as src,(out/'LOADS.bin').open('wb') as dst:
        dst.write(src.read(size))
    assert (out/'LOADS.bin').stat().st_size==size
    run([str(out/'engine'),str(out/'NETWORK.txt'),str(out/'LOADS.bin'),str(out/'SERIES.bin'),str(out/'VOLTAGES.bin'),'0'],check=True)
    matches={}
    for name in ('SERIES.bin','VOLTAGES.bin'):
        data=(out/name).read_bytes()
        with (archive/name).open('rb') as f:
            original=f.read(len(data))
        assert len(data)==n*8*(236 if name=='VOLTAGES.bin' else len((ROOT/'Substation/minute-engine-columns.txt').read_text().split()))
        assert data==original
        matches[name]=hashlib.sha256(data).hexdigest()
    return dict(minutes=n,meters=59,start_utc='2015-01-01T08:00:00Z',input_prefix_sha256=digest(out/'LOADS.bin'),
                compiler=subprocess.check_output(['c++','--version'],text=True).splitlines()[0],results_sha256=matches)


def facilities(out):
    import h5py
    import numpy as np
    import pandas as pd
    from build_fixed_facility_hdf import build_facilities
    dest=out/'facilities.h5'
    build_facilities(RELEASE/'facilities-fixed',dest)
    datasets=records=0
    with h5py.File(dest) as a,h5py.File(RELEASE/'synthoria.h5') as b:
        assert set(a)=={f'building{i}' for i in range(1,8)}
        names=[]
        a.visititems(lambda k,v:names.append(k) if isinstance(v,h5py.Dataset) and k.endswith('/table') else None)
        for k in names:
            x,y=a[k],b[k]
            assert x.shape==y.shape and x.dtype==y.dtype
            for start in range(0,len(x),65536):
                assert x[start:start+65536].tobytes()==y[start:start+65536].tobytes(),k
            datasets+=1
            records+=len(x)
    return dict(groups=7,logical_tables=datasets,table_rows=records,numpy=np.__version__,pandas=pd.__version__,h5py=h5py.__version__)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task',choices=['network-week','facility-hdf'])
    parser.add_argument('scratch',type=Path)
    parser.add_argument('--network-cache',type=Path)
    a=parser.parse_args()
    out=a.scratch/a.task
    out.mkdir(parents=True,exist_ok=False)
    result=network(out,a.network_cache) if a.task=='network-week' else facilities(out)
    (out/'replay-result.json').write_text(json.dumps(result,indent=2)+'\n')
    print(result)
