"""Assemble verified home shards with the original facility archive and verify the combined file."""
from pathlib import Path
from production_io import input_csv
import argparse
import gzip
import hashlib
import json
import os
import shutil
import tempfile
import h5py
import pandas as pd
from nilmtk import DataSet
from package_household_meters import W,KWH,MINUTES,START
import numpy as np


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def assemble(base,first,shards,output):
    output.mkdir(parents=True,exist_ok=True)
    out=output/'synthoria.h5'
    shutil.copy2(base,out)
    csv_folder=output/'household-electricity'
    csv_folder.mkdir(exist_ok=True)
    reports=[]
    with h5py.File(out,'r+') as dest:
        for i in range(1,57):
            folder=first if i==1 else shards/f'H{i:02d}'
            reports.append(json.loads((folder/f'H{i:02d}-meter.json').read_text()))
            with h5py.File(folder/'synthoria.h5','r') as src:
                for b in (7+i,63+i):
                    name=f'building{b}'
                    src.copy(name,dest)
            for suffix in ('minute-power','quarter-hour-energy'):
                name=f'SYN-H{i:02d}-{suffix}.csv'
                src=input_csv(folder/'household-electricity'/name)
                target=csv_folder/name
                if not target.exists():
                    if src.suffix=='.gz':
                        # Older staging runs stored compressed CSVs. Publish plain bytes.
                        with tempfile.NamedTemporaryFile(dir=csv_folder) as tmp:
                            with gzip.open(src,'rb') as old:
                                shutil.copyfileobj(old,tmp)
                            tmp.flush()
                            os.link(tmp.name,target)
                    else:
                        os.link(src,target)
    # Consistent upstream relationship for every residential electrical series.
    with pd.HDFStore(out,'a') as store:
        for b in range(8,120):
            attrs=store.get_node(f'/building{b}')._v_attrs
            m=attrs.metadata
            for j,record in m['elec_meters'].items():
                if j>1:record['submeter_of']=1
            attrs.metadata=m
    pd.DataFrame(reports).to_csv(csv_folder/'whole-home-validation.csv',index=False)


def validate_home(root,i):
    """Read both resolutions from the combined archive with NILMTK, in meter order."""
    ds=DataSet(str(root/'synthoria.h5'))
    folder=root/'household-electricity'
    hid=f'SYN-H{i:02d}'
    energy_expected=None
    try:
        for b,cols,quantity,step,file in [(7+i,W,'power',1,'minute-power'),(63+i,KWH,'energy',15,'quarter-hour-energy')]:
            path=input_csv(folder/f'{hid}-{file}.csv')
            data=pd.read_csv(path,float_precision='round_trip')
            idx=pd.date_range(START,periods=MINUTES//step,freq=f'{step}min')
            for t in ('timestamp_utc','datetime_local'):
                assert pd.DatetimeIndex(pd.to_datetime(data.pop(t),utc=True)).equals(idx)
            assert list(data)==cols
            if step==1:energy_expected=data.to_numpy().reshape(-1,15,len(cols)).sum(axis=1)/60000
            else:np.testing.assert_allclose(data,energy_expected,rtol=0,atol=1e-12)
            for j,col in enumerate(cols,1):
                meter=ds.buildings[b].elec[j]
                assert meter.metadata['name']==col
                blocks=meter.load(physical_quantity=quantity,ac_type='active',chunksize=2000000)
                table=next(blocks)
                assert table.index.equals(idx) and next(blocks,None) is None
                np.testing.assert_allclose(table.iloc[:,0],data[col],rtol=0,atol=1e-10)
    finally:
        ds.store.close()
    print(f'{hid}: both CSVs, interval energy and all NILMTK channels verified',flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('output',type=Path)
    p.add_argument('--base',type=Path)
    p.add_argument('--first',type=Path)
    p.add_argument('--shards',type=Path)
    p.add_argument('--verify-home',type=int)
    a=p.parse_args()
    if a.verify_home:validate_home(a.output,a.verify_home)
    else:assemble(a.base,a.first,a.shards,a.output)
