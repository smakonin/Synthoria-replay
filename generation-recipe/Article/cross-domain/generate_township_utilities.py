"""Generate the 56-home domestic-water/gas utility run from frozen inputs.

Preparation: python Article/cross-domain/prepare_township_inputs.py
Generation:  python Article/cross-domain/generate_township_utilities.py --workers 4
Export:      python Article/cross-domain/export_township_utilities.py
"""
from pathlib import Path
import argparse
import concurrent.futures
import contextlib
import hashlib
import json
import os
import time

os.environ.setdefault('OMP_NUM_THREADS','1')
os.environ.setdefault('OPENBLAS_NUM_THREADS','1')
import numpy as np

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
RUN=ROOT/'.private/township-utilities-run'
CACHE=RUN/'input-cache'
ASSIGNMENTS=HERE/'township-inputs/heating-efficiency-assignments.json'
HOMES=[f'SYN-H{i:02d}' for i in range(1,57)]


def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def run_home(home):
    from township_water import generate_home as water
    from township_gas import generate_home as gas
    started=time.monotonic()
    record=json.loads((CACHE/'records.json').read_text())[home]
    output=RUN/'homes'/home;output.mkdir(parents=True,exist_ok=True)
    code={p.name:sha(p) for p in [HERE/'township_water.py',HERE/'township_gas.py',HERE/'heating_assignments.py']}
    source=CACHE/(home+'-gas-source.npz')
    fingerprint={'record':hashlib.sha256(json.dumps(record,sort_keys=True).encode()).hexdigest(),
                 'source':sha(source),'assignments':sha(ASSIGNMENTS),'code':code,
                 'occupancy':json.loads((CACHE/'occupancy.json').read_text())['source_sha256']}
    receipt=output/'run-complete.json'
    if receipt.exists() and json.loads(receipt.read_text()).get('fingerprint')==fingerprint:
        return {'home_id':home,'resumed':True}
    with (output/'generation.log').open('w') as log,contextlib.redirect_stdout(log),contextlib.redirect_stderr(log):
        occupancy=np.load(CACHE/'occupancy.npy',mmap_mode='r')[:,int(home[-2:])-1]
        water(home,output,record=record,occupancy=occupancy,
              source_hashes={'frozen_workbook':sha(CACHE/'Synthoria Home Inputs.xlsx'),
                             'occupancy':fingerprint['occupancy']})
        result=gas(home,output,record,source,output/'water-request-minute.npz',assignment_path=ASSIGNMENTS)
    assert code=={p.name:sha(p) for p in [HERE/'township_water.py',HERE/'township_gas.py',HERE/'heating_assignments.py']},'Code changed during generation'
    report={'home_id':home,'fingerprint':fingerprint,'seconds':time.monotonic()-started,
            'water_npz_sha256':sha(output/'water-request-minute.npz'),
            'gas_npz_sha256':sha(output/'gas-results.npz')}
    receipt.write_text(json.dumps(report,indent=2)+'\n')
    return {k:report[k] for k in ['home_id','seconds']}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--workers',type=int,default=4);parser.add_argument('--homes',nargs='*');args=parser.parse_args()
    from heating_assignments import build
    records=json.loads((CACHE/'records.json').read_text())
    build(records,HERE/'township-inputs',source_workbook=CACHE/'Synthoria Home Inputs.xlsx')
    selected=args.homes or HOMES
    assert all((CACHE/(h+'-gas-source.npz')).exists() for h in selected),'Run input preparation first'
    completed=[]
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as pool:
        pending={pool.submit(run_home,h):h for h in selected}
        for future in concurrent.futures.as_completed(pending):
            home=pending[future]
            try:
                result=future.result();completed.append(home)
                print(json.dumps({'complete':len(completed),'of':len(selected),**result}),flush=True)
            except BaseException as error:
                print(json.dumps({'home_id':home,'failed':repr(error)}),flush=True)
                for f in pending:f.cancel()
                raise
    (RUN/'generation-run.json').write_text(json.dumps({'homes':sorted(completed),'count':len(completed),'assignment_sha256':sha(ASSIGNMENTS),'frozen_workbook_sha256':sha(CACHE/'Synthoria Home Inputs.xlsx')},indent=2)+'\n')
