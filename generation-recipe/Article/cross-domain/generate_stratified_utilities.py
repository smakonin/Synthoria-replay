"""Generate production stratified gas while reusing unchanged fixture requests."""
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor, as_completed
import argparse
import hashlib
import json
import os
import time

os.environ.setdefault('OMP_NUM_THREADS', '1')
os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RUN = ROOT / '.private/stratified-utilities-run'
HOMES = [f'SYN-H{i:02d}' for i in range(1, 57)]


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def run_home(home):
    from stratified_gas import generate_home
    started = time.monotonic()
    cache = RUN / 'input-cache'
    record = json.loads((cache / 'records.json').read_text())[home]
    assignments = cache / 'heating-efficiency-assignments.json'
    source = cache / (home + '-gas-source.npz')
    folder = RUN / 'homes' / home
    request = folder / 'water-request-minute.npz'
    code_paths = [HERE / 'stratified_gas.py', HERE / 'heating_assignments.py',
                  HERE / 'production-stratified-thermal.c', HERE / 'township_gas.py',
                  HERE / 'h05_gas.py']
    code_paths += sorted(HERE.glob('production_stratified*'))
    code = {p.name: sha(p) for p in code_paths if p.suffix in ['.py', '.c']}
    fingerprint = {'record': hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest(),
                   'source': sha(source), 'requests': sha(request), 'assignments': sha(assignments), 'code': code}
    receipt = folder / 'run-complete.json'
    if receipt.exists() and json.loads(receipt.read_text()).get('fingerprint') == fingerprint:
        return {'home_id': home, 'resumed': True}
    result = generate_home(home, folder, record, source, request, assignment_path=assignments)
    assert code == {p.name: sha(p) for p in code_paths if p.suffix in ['.py', '.c']}, 'Generation code changed during run'
    report = {'home_id': home, 'fingerprint': fingerprint, 'seconds': time.monotonic() - started,
              'water_npz_sha256': sha(request), 'gas_npz_sha256': sha(folder / 'gas-results.npz'),
              'thermal_model': '40-node stratified; 2.5-second integration of minute-average requests'}
    receipt.write_text(json.dumps(report, indent=2) + '\n')
    return {'home_id': home, 'seconds': report['seconds']}


def main():
    parser = argparse.ArgumentParser(); parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--homes', nargs='*'); args = parser.parse_args()
    selected = args.homes or HOMES
    assert set(selected) <= set(HOMES)
    assert (RUN / 'input-reuse-proof.json').exists(), 'Prepare the verified fixture/native inputs first'
    completed = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        jobs = {pool.submit(run_home, home): home for home in selected}
        for future in as_completed(jobs):
            result = future.result(); completed.append(result['home_id'])
            print(json.dumps({'complete': len(completed), 'of': len(selected), **result}), flush=True)
    cache = RUN / 'input-cache'
    report = {'homes': sorted(completed), 'count': len(completed),
              'assignment_sha256': sha(cache / 'heating-efficiency-assignments.json'),
              'frozen_workbook_sha256': sha(cache / 'Synthoria Home Inputs.xlsx'),
              'driver_sha256': sha(Path(__file__))}
    (RUN / 'generation-run.json').write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    main()
