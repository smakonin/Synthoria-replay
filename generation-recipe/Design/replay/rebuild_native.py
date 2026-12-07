"""Run the archived generator once per home, with original inputs and new output directories."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
import sys
from test_product import ROOT, RELEASE, digest


def run(work,workers):
    pilot=Path('Article/pilot/2026-12-04-households')
    original=ROOT/'.private/native-household-run'
    frozen=original/'original-source'
    tree=work/'native-inputs'
    (tree/pilot).mkdir(parents=True,exist_ok=True)
    for item in (ROOT/pilot).iterdir():
        dst=tree/pilot/item.name
        if dst.exists() or item.name=='__pycache__':continue
        if (frozen/pilot/item.name).exists():shutil.copy2(frozen/pilot/item.name,dst)
        else:dst.symlink_to(item)
    if not (tree/'.private').exists():(tree/'.private').symlink_to(ROOT/'.private')
    (tree/'final_dataset').mkdir(exist_ok=True)
    for name in ['Synthoria Home Inputs.xlsx','pv-initial-snow-cover-2015.csv','household-lighting-fixtures.csv']:
        dst=tree/'final_dataset'/name
        if not dst.exists():dst.symlink_to(frozen/'final_dataset'/name if (frozen/'final_dataset'/name).exists() else RELEASE/name)
    (work/'raw').mkdir(exist_ok=True)
    def one(i):
        home=f'SYN-H{i:02d}'
        dest=work/'raw'/home[-3:]
        if not dest.exists():
            with (work/(home+'.log')).open('w') as log:
                subprocess.run([sys.executable,str(tree/pilot/'generate_household_loads.py'),'--home',home,'--days','1096','--output',str(dest)],stdout=log,stderr=subprocess.STDOUT,check=True)
        checks={}
        for ref in sorted((original/home[-3:]/home).iterdir()):
            other=dest/home/ref.name
            checks[ref.name]=digest(ref,ref.suffix=='.gz')==digest(other,ref.suffix=='.gz')
        assert len(checks)==5
        print(home,checks,flush=True)
        return home,checks
    with ThreadPoolExecutor(workers) as pool: results=dict(pool.map(one,range(1,57)))
    (work/'native-comparison.json').write_text(json.dumps(results,indent=2)+'\n')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('work',type=Path);p.add_argument('--workers',type=int,default=4)
    a=p.parse_args();run(a.work.resolve(),a.workers)
