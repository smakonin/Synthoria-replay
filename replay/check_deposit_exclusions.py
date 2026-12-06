"""Check known internal records against the staged deposit and live GitHub repository."""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import zipfile

import h5py

ROOT = Path(__file__).resolve().parents[2]
REPO = 'smakonin/Synthoria-replay'
ALIASES = ('sawmill-quarter-hour-power', 'gasstation-donor-days', 'sawmill-source-blocks',
           'watershed-weather-estimates', 'household-bath-scheduling', 'ccid-annual-operations')


def run(*args):
    return subprocess.check_output(args)


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def audit(root, scratch):
    deposit = root / 'final_final'
    private = scratch / 'internal'
    run('git', 'clone', '--quiet', '--branch', 'main',
        'https://github.com/'+REPO+'.git', private)
    run('git', '-C', private, 'checkout', '--quiet', 'a5b1ce41d50fe01d294ad580da2cd67807f0ade6')
    sources = sorted(p for folder in ('provenance', 'validation') for p in (private / folder).rglob('*.csv'))
    required = {'faux-mill-quarter-hour.csv', 'station-donor-days.csv', 'source-block-assignments.csv',
                'pv-warmup-2014-12-snowfall.csv', 'gap-estimates.csv', 'household-bath-scheduling.csv',
                'intake-operations-annual.csv'}
    if not required <= {p.name for p in sources}:
        raise ValueError('Private repository is missing expected reference records')
    review = root / 'Article/deposit-review'
    previews = [review / (name + '-preview.csv') for name in (*ALIASES, 'solar-warmup-snowfall')]
    references = sources + previews + [review / 'watershed-weather-estimates.csv']
    names = {p.name.casefold() for p in references} | {name+'.csv' for name in ALIASES}
    hashes = {sha(p) for p in references}
    sizes = {p.stat().st_size for p in references}
    findings = set()

    def check(path, digest=None):
        if Path(path).name.casefold() in names or digest in hashes:
            findings.add(path)

    staged = {p.relative_to(deposit).as_posix(): p for p in deposit.rglob('*') if p.is_file()}
    for name, path in staged.items():
        check(name, sha(path) if path.stat().st_size in sizes else None)
    with zipfile.ZipFile(deposit / 'home-inputs.xlsx') as workbook:
        for member in workbook.infolist():
            check(member.filename, hashlib.sha256(workbook.read(member)).hexdigest()
                  if member.file_size in sizes else None)
    with h5py.File(deposit / 'Synthoria-NILMTK.h5') as archive:
        def visit(name, obj):
            check(name)
            if isinstance(obj, h5py.Dataset) and '/release_records/' in name:
                check(name, hashlib.sha256(obj[:].tobytes()).hexdigest())
        archive.visititems(visit)

    manifest = deposit / 'release-inventory.csv'
    with manifest.open(newline='') as stream:
        rows = list(csv.DictReader(stream))
    inventory = {r['FILENAME']: r for r in rows}
    if len(rows) != len(inventory) or set(inventory) != set(staged) - {manifest.name}:
        raise ValueError('Inventory and staged file list differ')
    for name, row in inventory.items():
        check(name, row['SHA256'])
    receipt = json.loads((root / 'Design/replay/deposit-gas-events-replay.json').read_text())
    events = 0
    for number in range(1, 57):
        name = f'house{number:02}-gas-events.csv'
        path = staged[name]
        expected = receipt['files'][name]
        with path.open(newline='') as stream:
            count = sum(1 for _ in csv.DictReader(stream))
        if (count != expected['events'] or sha(path) != expected['generated_sha256']
                or inventory[name]['SHA256'] != expected['generated_sha256']
                or path.stat().st_size != int(inventory[name]['SIZE_BYTES'])):
            raise ValueError(f'Gas-event mismatch: {name}')
        events += count

    public = scratch / 'release.git'
    run('git', 'clone', '--bare', '--quiet', 'https://github.com/'+REPO+'.git', public)
    def git(*args):
        return run('git', '-C', public, *args)
    commits = git('rev-list', '--all').splitlines()
    allowed = {p.relative_to(private).as_posix(): sha(p) for p in sources}
    main = git('rev-parse', 'refs/heads/main').strip()
    verified = set()
    blob_hashes = {}
    for commit in commits:
        for entry in git('ls-tree', '-rlz', commit.decode()).split(b'\0'):
            if not entry:
                continue
            meta, raw_path = entry.split(b'\t', 1)
            _, kind, oid, size = meta.split()
            path = raw_path.decode()
            digest = None
            if kind == b'blob' and int(size) in sizes:
                if oid not in blob_hashes:
                    blob_hashes[oid] = hashlib.sha256(git('cat-file', 'blob', oid.decode())).hexdigest()
                digest = blob_hashes[oid]
            if path in allowed and digest == allowed[path]:
                if commit == main:
                    verified.add(path)
            else:
                check(path, digest)
    for missing in allowed.keys() - verified:
        findings.add('Missing or changed on main: ' + missing)
    pages = json.loads(run('gh', 'api', '--paginate', '--slurp', f'repos/{REPO}/releases'))
    assets = []
    release_ids = [release['id'] for page in pages for release in page]
    for release_id in release_ids:
        asset_pages = json.loads(run('gh','api','--paginate','--slurp',
                                     f'repos/{REPO}/releases/{release_id}/assets'))
        for page in asset_pages:
            for asset in page:
                digest = asset.get('digest') or ''
                if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
                    raise ValueError(f"Missing SHA-256 for GitHub asset {asset['name']}")
                check(asset['name'], digest.split(':')[1])
                assets.append({'name': asset['name'], 'digest': digest})
    return dict(status='failed' if findings else 'passed', checked_utc=datetime.now(timezone.utc).isoformat(),
                repository=REPO, main_commit=main.decode(),
                private_reference_commit=run('git','-C',private,'rev-parse','HEAD').decode().strip(),
                private_records=len(sources), additional_reference_files=len(references)-len(sources),
                github_allowed_paths_verified=sorted(verified),
                github_policy='Reference CSVs allowed only at exact provenance/ and validation/ paths with matching hashes; deposit and release assets have no exceptions.',
                scope='Basenames, review aliases and exact SHA-256 matches; staged files, HDF5 release records, workbook members, reachable branch/tag history and GitHub release assets.',
                reachable_commits=len(commits), releases=len(release_ids), assets=assets,
                deposit_inventory_sha256=sha(manifest), inventory_entries=len(rows),
                gas_logs_verified=56, gas_events=events, findings=sorted(findings))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, default=ROOT)
    parser.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory() as scratch:
        result = audit(args.project.resolve(), Path(scratch))
    args.receipt.write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result))
    raise SystemExit(result['status'] != 'passed')
