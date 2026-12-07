"""Compare a clean adopted utility replay against SHA-anchored issued records.

References are read only in this comparison phase. They are not generation
inputs. Exact archive identity verifies every saved byte; if an NPZ container
differs, every named array is compared for shape, dtype and exact value equality.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import time

import numpy as np

ROOT=Path(__file__).resolve().parents[2]
HOMES=[f'SYN-H{i:02d}' for i in range(1,57)]
PRIVATE_ARCHIVES=('water-request-minute.npz','gas-results.npz',
                  'gas-tank-checkpoints.npz','gas-burner-substeps.npz')
PRIVATE_SUMMARIES=('water-daily.csv','gas-daily.csv',
                   'gas-annual-summary.csv','water-heater-node-checkpoints.csv')
PUBLIC_ROOT_CSVS=('household-water-total-minute.csv','household-water-tank-withdrawal-minute.csv',
 'household-gas-total-minute.csv','household-gas-space-heating-minute.csv',
 'household-gas-water-heating-minute.csv','household-gas-cooking-minute.csv',
 'household-gas-useful-heat-minute.csv','household-utilities-daily.csv',
 'household-water-heater-exceptions.csv','household-water-heater-node-checkpoints.csv',
 'household-heating-efficiency.csv')


def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def write_json(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name('.'+path.name+'.partial')
    temp.write_text(json.dumps(value,indent=2,ensure_ascii=False,allow_nan=False)+'\n');temp.replace(path)


def freeze_references(work):
    target=work/'comparison-reference-inputs.json'
    if target.exists():raise FileExistsError('Reference freeze already exists')
    release=ROOT/'final_dataset';inventory=release/'release-inventory.csv'
    coverage=json.loads((release/'ds23-coverage.json').read_text())
    assert coverage['collection_status']=='complete' and sha(inventory)==coverage['inventory_sha256']
    with inventory.open(newline='') as f:index={r['path']:r for r in csv.DictReader(f)}
    public=list(PUBLIC_ROOT_CSVS)
    public += ['household-utility-events/'+p.name for p in sorted((release/'household-utility-events').glob('*.csv'))]
    public += ['household-utility-bills/'+p.name for p in sorted((release/'household-utility-bills').glob('*.csv'))]
    public += ['household-heating-efficiency.json','household-water-heater-schema.json']
    report={'issued_inventory_sha256':sha(inventory),'issued_coverage_sha256':sha(release/'ds23-coverage.json'),
      'issued_payload_file_count':coverage['file_count'],
      'role':'Comparison-only issued target identities, not computational inputs.',
      'public':{n:{'sha256':index[n]['sha256'],'bytes':int(index[n]['bytes'])} for n in public},'private':{}}
    production=ROOT/'.private/stratified-utilities-run/homes'
    for home in HOMES:
        report['private'][home]={n:sha(production/home/n) for n in PRIVATE_ARCHIVES+PRIVATE_SUMMARIES}
        guard=json.loads((production/home/'run-complete.json').read_text())
        assert guard['gas_npz_sha256']==report['private'][home]['gas-results.npz']
        assert guard['water_npz_sha256']==report['private'][home]['water-request-minute.npz']
    write_json(target,report)
    print('Froze comparison-only references:',len(report['public']),'public files;56 homes.',flush=True)


def compare_archive(fresh,issued,expected):
    a,b=sha(fresh),sha(issued)
    if b!=expected:raise RuntimeError('Issued private reference changed: '+str(issued))
    with np.load(fresh) as x,np.load(issued) as y:
        keys=x.files
        if set(keys)!=set(y.files):return {'archive_byte_match':False,'all_arrays_exact':False,'reason':'named array set differs'}
        errors=[]
        if a!=b:
            for key in keys:
                u,v=x[key],y[key]
                if u.shape!=v.shape or u.dtype!=v.dtype:
                    errors.append({'array':key,'reason':'shape/dtype differs'});continue
                same=np.array_equal(u,v,equal_nan=True) if u.dtype.kind in 'fc' else np.array_equal(u,v)
                if not same:
                    item={'array':key,'reason':'values differ'}
                    if u.dtype.kind in 'fciu':
                        finite=np.isfinite(u)&np.isfinite(v)
                        if finite.any():item['maximum_finite_absolute_difference']=float(np.max(np.abs(u[finite]-v[finite])))
                    errors.append(item)
    return {'rebuilt_sha256':a,'issued_sha256':b,'archive_byte_match':a==b,
            'named_arrays':len(keys),'all_arrays_exact':not errors,'differences':errors,
            'verification':'Whole NPZ SHA256 identity covers all arrays.' if a==b else 'Every named array checked for dtype,shape and exact values; NaNs agree.'}


def compare_homes(work,wait=False):
    references=json.loads((work/'comparison-reference-inputs.json').read_text())
    fresh=work/'.private/stratified-utilities-run/homes';issued=ROOT/'.private/stratified-utilities-run/homes'
    proofs=[];started=time.monotonic()
    for home in HOMES:
        while not (fresh/home/'run-complete.json').is_file():
            if not wait:raise FileNotFoundError(fresh/home/'run-complete.json')
            if time.monotonic()-started>3600:raise TimeoutError('Replay did not finish '+home)
            time.sleep(1)
        arrays={n:compare_archive(fresh/home/n,issued/home/n,references['private'][home][n]) for n in PRIVATE_ARCHIVES}
        csvs={}
        for name in PRIVATE_SUMMARIES:
            old=sha(issued/home/name);new=sha(fresh/home/name)
            assert old==references['private'][home][name],('Private summary reference changed',home,name)
            csvs[name]={'issued_sha256':old,'rebuilt_sha256':new,'byte_match':old==new}
        proof={'home_id':home,'archive_comparisons':arrays,'summary_CSV_comparisons':csvs,
          'all_arrays_exact':all(a['all_arrays_exact'] for a in arrays.values()),
          'all_summary_CSVs_byte_match':all(a['byte_match'] for a in csvs.values())}
        proofs.append(proof);write_json(work/'home-comparisons'/f'{home}.json',proof)
        print(json.dumps({'compared_home':home,'all_arrays_exact':proof['all_arrays_exact'],
          'all_summary_CSVs_byte_match':proof['all_summary_CSVs_byte_match']}),flush=True)
    result={'home_count':56,'minutes_per_home':1578240,'household_minutes':88381440,
      'archive_pairs':56*len(PRIVATE_ARCHIVES),'named_arrays':sum(a['named_arrays'] for p in proofs for a in p['archive_comparisons'].values()),
      'archive_byte_matches':sum(a['archive_byte_match'] for p in proofs for a in p['archive_comparisons'].values()),
      'summary_CSV_pairs':56*len(PRIVATE_SUMMARIES),
      'all_arrays_exact':all(p['all_arrays_exact'] for p in proofs),
      'all_summary_CSVs_byte_match':all(p['all_summary_CSVs_byte_match'] for p in proofs),
      'homes':proofs,'checker_sha256':sha(Path(__file__)),'reference_manifest_sha256':sha(work/'comparison-reference-inputs.json')}
    write_json(work/'home-replay-comparison.json',result)
    if not result['all_arrays_exact'] or not result['all_summary_CSVs_byte_match']:
        raise SystemExit('Clean home outputs differ; inspect home-replay-comparison.json')


def compare_public(work):
    reference=json.loads((work/'comparison-reference-inputs.json').read_text())
    fresh=work/'.private/stratified-utilities-run/release-staging';issued=ROOT/'final_dataset';results=[]
    for name,expected in reference['public'].items():
        old,new=sha(issued/name),sha(fresh/name)
        if old!=expected['sha256']:raise RuntimeError('Issued public comparison target changed: '+name)
        results.append({'path':name,'issued_sha256':old,'rebuilt_sha256':new,'byte_match':old==new})
    expected={n for n in reference['public'] if n.endswith('.csv')}
    actual={str(p.relative_to(fresh)) for p in fresh.glob('household-*.csv')}
    actual|={str(p.relative_to(fresh)) for directory in ['household-utility-events','household-utility-bills'] for p in (fresh/directory).glob('*.csv')}
    result={'public_files_compared':len(results),'CSV_files_compared':len(expected),
      'byte_matches':sum(r['byte_match'] for r in results),'all_bytes_match':all(r['byte_match'] for r in results),
      'unexpected_CSVs':sorted(actual-expected),'missing_CSVs':sorted(expected-actual),
      'files':results,'checker_sha256':sha(Path(__file__)),
      'reference_manifest_sha256':sha(work/'comparison-reference-inputs.json')}
    write_json(work/'public-replay-comparison.json',result)
    print(json.dumps({k:v for k,v in result.items() if k!='files'},indent=2),flush=True)
    if not result['all_bytes_match'] or result['unexpected_CSVs'] or result['missing_CSVs']:
        raise SystemExit('Public replay differs; inspect public-replay-comparison.json')


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--work',type=Path,required=True)
    p.add_argument('--phase',choices=('freeze','homes','public'),required=True);p.add_argument('--wait',action='store_true');a=p.parse_args()
    if a.phase=='freeze':freeze_references(a.work.resolve())
    elif a.phase=='homes':compare_homes(a.work.resolve(),a.wait)
    else:compare_public(a.work.resolve())


if __name__=='__main__':main()
