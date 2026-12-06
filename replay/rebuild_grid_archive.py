"""Package newly simulated native homes, run DS21, and assemble and validate DS22."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep, monotonic
import hashlib

ROOT = Path(os.environ['SYNTHORIA_INPUTS']).resolve()
RELEASE = ROOT / 'final_dataset'


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()

PILOT=ROOT/'Article/pilot/2026-12-04-households'
REGISTERS=('F1 mill load connections.csv','F1 service connections.csv','F2 service connections.csv',
           'West Hydro station connections.csv','feeder-customers.csv','service-transformer-ratings.csv')


def run(*command):
    subprocess.run([str(x) for x in command],check=True)


def pack(work,i):
    hid=f'SYN-H{i:02d}'
    home=hid[-3:]
    shard=work/'shards'/home
    if shard.is_dir():return
    start=monotonic()
    while not (work/'raw'/home/hid).is_dir():
        if monotonic()-start>7200:raise TimeoutError(hid)
        sleep(5)
    import sys
    sys.path.insert(0,str(PILOT))
    from package_household_meters import package
    with TemporaryDirectory(dir=shard.parent) as tmp:
        dest=Path(tmp)/home
        dest.mkdir()
        result=package(work/'raw',dest/'household-electricity',dest/'synthoria.h5',i)
        (dest/'validation.json').write_text(json.dumps(result,indent=2)+'\n')
        dest.rename(shard)
    print('Packaged',hid,flush=True)


def setup(work):
    rel=work/'final_dataset'
    rel.mkdir(exist_ok=True)
    for name in REGISTERS:
        if not (rel/name).exists():(rel/name).symlink_to(RELEASE/name)
    if not (rel/'facilities-fixed').exists():(rel/'facilities-fixed').symlink_to(RELEASE/'facilities-fixed')
    sub=work/'Substation'
    sub.mkdir(exist_ok=True)
    for src in (ROOT/'Substation').iterdir():
        dest=sub/src.name
        if dest.exists() or src.name=='__pycache__' or src.is_symlink():continue
        if src.suffix=='.py':shutil.copy2(src,dest)
        else:dest.symlink_to(src)
    return rel


def assemble_homes(work,rel):
    import h5py
    import numpy as np
    import pandas as pd
    homes=rel/'household-electricity'
    homes.mkdir(exist_ok=True)
    reports=[];inventory=[]
    if not (homes/'channel-inventory.csv').exists():(homes/'channel-inventory.csv').symlink_to(RELEASE/'household-electricity/channel-inventory.csv')
    with TemporaryDirectory(dir=work) as tmp:
        base=Path(tmp)/'homes.h5'
        # Only the device catalogue and dataset name are reused, never a meter group.
        with pd.HDFStore(ROOT/'.private/native-household-stage/synthoria.h5','r') as definitions,pd.HDFStore(base,'w') as store:
            store.root._v_attrs.metadata=definitions.root._v_attrs.metadata
        with h5py.File(base,'a') as target:
            for name in REGISTERS:
                key='network_'+Path(name).stem.replace(' ','_').replace('-','_')
                target.attrs[key]=np.bytes_((rel/name).read_bytes())
            for i in range(1,57):
                shard=work/'shards'/f'H{i:02d}'
                reports.append(json.loads((shard/'validation.json').read_text()))
                with h5py.File(shard/'synthoria.h5') as source:
                    for b in (7+i,63+i):source.copy(f'building{b}',target)
                for b,suffix,count in [(7+i,'minute-power',1578240),(63+i,'quarter-hour-energy',105216)]:
                    name=f'SYN-H{i:02d}-{suffix}.csv'
                    dest=homes/name
                    if not dest.exists():os.link(shard/'household-electricity'/name,dest)
                    inventory.append(dict(file=name,home=f'SYN-H{i:02d}',building=b,rows=count,electrical_channels=27,sha256=digest(dest)))
        base.replace(work/'households.h5')
    pd.DataFrame(reports).to_csv(homes/'whole-home-validation.csv',index=False)
    with (homes/'file-inventory.csv').open('w',newline='') as f:
        writer=csv.DictWriter(f,inventory[0]);writer.writeheader();writer.writerows(inventory)
    with (RELEASE/'household-electricity/file-inventory.csv').open() as f:
        reference={r['file']:r['sha256'] for r in csv.DictReader(f)}
    (work/'household-csv-comparison.json').write_text(json.dumps({r['file']:r['sha256']==reference[r['file']] for r in inventory},indent=2)+'\n')
    link=rel/'synthoria.h5'
    if not link.exists():link.symlink_to(work/'households.h5')


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('work',type=Path)
    parser.add_argument('stage',choices=('package','grid','archive','validate'))
    parser.add_argument('--workers',type=int,default=4)
    a=parser.parse_args();work=a.work.resolve();rel=setup(work)
    if a.stage=='package':
        (work/'shards').mkdir(exist_ok=True)
        with ThreadPoolExecutor(a.workers) as pool:
            # Isolate the memory and HDF5 library state for each concurrent writer.
            def invoke(i):
                run(sys.executable,'-c','import sys;from pathlib import Path;from rebuild_grid_archive import pack;pack(Path(sys.argv[1]),int(sys.argv[2]))',work,i)
            old=os.getcwd()
            try:
                os.chdir(Path(__file__).resolve().parent)
                list(pool.map(invoke,range(1,57)))
            finally:os.chdir(old)
        assemble_homes(work,rel)
    if a.stage=='grid':
        if (rel/'synthoria.h5').resolve()!=work/'households.h5':
            raise ValueError('The grid cross-check requires the fresh household archive')
        run(sys.executable,work/'Substation/run_minute_simulation.py','--released-homes','--output-dir',rel/'west-hydro',
            '--scratch-dir',work/'solver-scratch','--reference-exceptions',ROOT/'Substation/Archive/DS21-before-tap-adjustment/release/meter-voltage-exceptions.csv')
    if a.stage=='archive':
        run(sys.executable,ROOT/'Design/build_combined_archive.py','--release',rel,'--base',work/'households.h5','--output',work/'combined.h5')
    if a.stage=='validate':
        run(sys.executable,ROOT/'Design/validate_combined_archive.py','--archive',work/'combined.h5','--release',rel,
            '--previous',RELEASE/'synthoria.h5','--workers',a.workers,'--output',work/'ds22-validation.json')
        link=rel/'synthoria.h5'
        if not link.is_symlink():raise ValueError('Expected replay staging symlink')
        completed=rel/'.completed-archive'
        completed.symlink_to(work/'combined.h5')
        completed.replace(link)


if __name__=='__main__':main()
