"""Replay resident states, fixture requests and adopted stratified gas from new native output."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
import sys
from time import sleep
from test_product import ROOT, RELEASE


def prepare_water(work,workers):
    """Regenerate source caches and fixtures without invoking mixed-tank gas."""
    import numpy as np
    cross=work/'Article/cross-domain'
    sys.path.insert(0,str(cross))
    import prepare_township_inputs as prepare
    from township_water import generate_home as water
    run=work/'.private/stratified-utilities-run';cache=run/'input-cache'
    prepare.CACHE=cache
    records=json.loads((cache/'records.json').read_text())
    prepare.matrix('household-indoor-temperature-minute.csv','indoor.npy','float64')
    prepare.matrix('household-occupancy-minute.csv','occupancy.npy','uint8')
    occupancy=np.load(cache/'occupancy.npy',mmap_mode='r')
    workbook_hash=prepare.sha(cache/'Synthoria Home Inputs.xlsx')
    occupancy_hash=json.loads((cache/'occupancy.json').read_text())['source_sha256']
    def one(home):
        prepare.extract_native(home)
        target=run/'homes'/home
        water(home,target,record=records[home],occupancy=occupancy[:,int(home[-2:])-1],
              source_hashes={'frozen_workbook':workbook_hash,'occupancy':occupancy_hash})
        receipt={'home_id':home,'fixture_requests_reused_without_change':False,
                 'fixture_requests_regenerated_from_new_native':True,
                 'source_npz_sha256':prepare.sha(cache/(home+'-gas-source.npz')),
                 'water_files_sha256':{p.name:prepare.sha(p) for p in target.iterdir() if p.suffix in ('.npz','.csv')},
                 'note':'The production provenance filename is retained; this replay regenerates fixture requests from new native events and frozen assignments rather than copying issued water or gas outputs.'}
        (target/'water-reuse.json').write_text(json.dumps(receipt,indent=2)+'\n')
        return home
    with ThreadPoolExecutor(max_workers=workers) as pool:
        homes=list(pool.map(one,sorted(records)))
    proof={'home_count':len(homes),'homes':homes,'fixture_requests_regenerated_from_new_native':True,
           'native_comparison_sha256':prepare.sha(work/'native-comparison.json'),
           'note':'The production preparation-gate filename is retained, but this replay regenerates native caches and fixture requests rather than copying old gas outputs.'}
    (run/'input-reuse-proof.json').write_text(json.dumps(proof,indent=2)+'\n')


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('work',type=Path)
    parser.add_argument('--state-python',required=True)
    parser.add_argument('--workers',type=int,default=4)
    parser.add_argument('--phase',choices=('all','prepare-water','export'),default='all',help=argparse.SUPPRESS)
    args=parser.parse_args();work=args.work.resolve()
    rel=work/'final_dataset'
    if args.phase=='prepare-water':
        prepare_water(work,args.workers)
        return
    if args.phase=='export':
        sys.path.insert(0,str(work/'Article/cross-domain'))
        import export_stratified_utilities as exporter
        exporter.FINAL=rel
        exporter.export()
        return
    private=work/'.private'
    private.mkdir(exist_ok=True)
    for path,source in [(private/'native-household-run',work/'raw'),(work/'Design',ROOT/'Design'),
                        (rel/'lawn-water',RELEASE/'lawn-water'),
                        (rel/'household-cold-water-inlet-daily.csv',RELEASE/'household-cold-water-inlet-daily.csv'),
                        (rel/'Synthoria Home Inputs.xlsx',ROOT/'.private/stratified-utilities-run/input-cache/Synthoria Home Inputs.xlsx')]:
        if not path.exists():path.symlink_to(source)
    cache=private/'stratified-utilities-run/input-cache'
    cache.mkdir(parents=True,exist_ok=True)
    frozen=ROOT/'.private/stratified-utilities-run/input-cache'
    for name in ['Synthoria Home Inputs.xlsx','records.json','heating-efficiency-assignments.json','heating-efficiency-assignments.csv']:
        shutil.copy2(frozen/name,cache/name)
    pilot=Path('Article/pilot/2026-12-04-households')
    (work/pilot).parent.mkdir(parents=True,exist_ok=True)
    if not (work/pilot).exists():(work/pilot).symlink_to(ROOT/pilot)
    cross=work/'Article/cross-domain'
    shutil.copytree(ROOT/'Article/cross-domain',cross,dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns('__pycache__','H05','stratified-tank-pilot','hot-water-investigation'))
    while not (work/'native-comparison.json').is_file():
        sleep(10)
    script=Path(__file__).resolve()
    for cmd in [[args.state_python,ROOT/pilot/'export_household_states.py',work/'raw',rel,'--workers',args.workers,'--report',work/'state-validation.json'],
                [sys.executable,script,work,'--state-python',args.state_python,'--workers',args.workers,'--phase','prepare-water'],
                [sys.executable,cross/'generate_stratified_utilities.py','--workers',args.workers],
                [args.state_python,script,work,'--state-python',args.state_python,'--workers',args.workers,'--phase','export']]:
        subprocess.run(list(map(str,cmd)),check=True)


if __name__=='__main__':main()
