"""Rebuild the 2015–2017 electrical release from the frozen inputs and compare it with the issue."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

HERE = Path(__file__).resolve().parent
PILOT = Path('Article/pilot/2026-12-04-households')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check_inputs(bundle, reference, records, network):
    receipt = json.loads((records/'bundle/verification.json').read_text())
    baseline = json.loads((records/'deep1/archive-comparison.json').read_text())
    supplemental = json.loads((records/'deep1/host.json').read_text())['supplemental_grid_inputs']
    checks = [(bundle, receipt['archives']['township-replay-arm64.zip']['sha256']),
              (reference, baseline['issued_sha256'])]
    checks.extend((network/name, supplemental[name]) for name in
                  ('West Hydro transformer sizing.json','feeder-conductor-summary.json'))
    for path, expected in checks:
        if digest(path) != expected:
            raise ValueError(f'Incorrect release revision: {path}')


def rebuild(bundle, reference, records, network, work, workers):
    work.mkdir(mode=0o700, parents=True, exist_ok=False)
    inputs = work/'inputs'
    with zipfile.ZipFile(bundle) as archive:
        archive.extractall(inputs)
    for name in ('West Hydro transformer sizing.json','feeder-conductor-summary.json'):
        shutil.copy2(network/name, inputs/'Substation'/name)
    (inputs/'final_dataset/synthoria.h5').symlink_to(reference)
    tree = work/'native-project'
    frozen = inputs/'.private/native-household-run/original-source'
    shutil.copytree(inputs/PILOT, tree/PILOT)
    shutil.copytree(frozen/PILOT, tree/PILOT, dirs_exist_ok=True)
    (tree/'.private').symlink_to(inputs/'.private', target_is_directory=True)
    (tree/'final_dataset').mkdir()
    for name in ('household-lighting-fixtures.csv','pv-initial-snow-cover-2015.csv','Synthoria Home Inputs.xlsx'):
        source = frozen/'final_dataset'/name
        (tree/'final_dataset'/name).symlink_to(source if source.exists() else inputs/'final_dataset'/name)
    (work/'raw').mkdir()
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', SYNTHORIA_INPUTS=str(inputs))
    def generate(i):
        home = f'H{i:02d}'
        command = [sys.executable, tree/PILOT/'generate_household_loads.py', '--home', 'SYN-'+home,
                   '--days','1096','--hue',inputs/'donors/HUE','--output',work/'raw'/home]
        with (work/f'{home}.log').open('w') as log:
            subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(generate, range(1,57)))
    for stage in ('package','grid','archive','validate'):
        subprocess.run([sys.executable,HERE/'rebuild_grid_archive.py',work,stage,'--workers',str(workers)],env=env,check=True)
    subprocess.run([sys.executable,HERE/'compare_archive.py',work,inputs/'final_dataset',work/'archive-comparison.json'],check=True)
    prior = json.loads((records/'clean-results.json').read_text())
    hashes = {name:item['issued'] for name,item in prior['network_files'].items() if name.endswith('.csv')}
    results = {name:digest(work/'final_dataset/west-hydro'/name)==value for name,value in hashes.items()}
    (work/'grid-csv-comparison.json').write_text(json.dumps(results,indent=2)+'\n')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path, help='Private replay-input ZIP')
    parser.add_argument('reference', type=Path, help='Issued synthoria.h5')
    parser.add_argument('work', type=Path, help='New directory for this run')
    parser.add_argument('--records', required=True, type=Path, help='Local project Design/replay directory with reference receipts')
    parser.add_argument('--network', required=True, type=Path, help='Local project Substation directory')
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--check-only', action='store_true', help='Verify input and network design checksums and exit')
    args = parser.parse_args()
    if args.workers < 1:
        parser.error('--workers must be positive')
    check_inputs(args.bundle,args.reference,args.records,args.network)
    print('Verified the replay bundle, issued archive and network design inputs.', flush=True)
    if not args.check_only:
        rebuild(args.bundle.resolve(),args.reference.resolve(),args.records.resolve(),args.network.resolve(),args.work.resolve(),args.workers)
