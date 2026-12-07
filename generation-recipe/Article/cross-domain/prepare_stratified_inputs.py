"""Reuse verified activity/native histories for the new stratified utility run.

The workbook/record upgrade is performed separately, with a cell-level proof.
The old mixed-tank run remains untouched for historical pilot reproducibility.
"""
from pathlib import Path
import ast
import hashlib
import json
import shutil

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OLD = ROOT / '.private/township-utilities-run'
RUN = ROOT / '.private/stratified-utilities-run'
HOMES = [f'SYN-H{i:02d}' for i in range(1, 57)]
WATER_FILES = ['water-request-minute.npz', 'water-events.csv', 'water-daily.csv',
               'water-annual-summary.csv', 'water-generation.json', 'water-inputs.json',
               'shower-trials.csv', 'toilet-trials.csv', 'bath-trials.csv', 'water-methods.txt']


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def copy_checked(source, target):
    wanted = sha(source)
    target.parent.mkdir(exist_ok=True, parents=True)
    if not target.exists() or sha(target) != wanted:
        shutil.copy2(source, target)
    assert sha(target) == wanted
    return wanted


def prepare():
    cache = RUN / 'input-cache'
    records = json.loads((cache / 'records.json').read_text())
    previous = json.loads((OLD / 'input-cache/records.json').read_text())
    assert sorted(records) == HOMES == sorted(previous)
    # All literal fixture parameters used by the unchanged water generator must
    # match. Resident and school records must also be exactly preserved.
    tree = ast.parse((HERE / 'township_water.py').read_text())
    fields = sorted({node.slice.value for node in ast.walk(tree)
                     if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
                     and node.value.id == 'h' and isinstance(node.slice, ast.Constant)
                     and isinstance(node.slice.value, str)})
    reports = []
    for home in HOMES:
        old, new = previous[home], records[home]
        for field in fields:
            assert old['values'][field] == new['values'][field], (home, 'water parameter changed', field)
        for key in ['adult_records', 'school_record']:
            assert old[key] == new[key], (home, 'resident/routine change', key)
        for field in ['Adults', 'Children', 'Weekday occupancy', 'Weekend occupancy',
                      'Primary heating', 'Backup heating', 'Insulation / envelope',
                      'Floor area (m²)', 'Cooking fuel', 'Parcel ID']:
            assert old['values'][field] == new['values'][field], (home, field)
        source = OLD / 'input-cache' / (home + '-gas-source.npz')
        source_hash = copy_checked(source, cache / source.name)
        if source.with_suffix('.json').exists():
            copy_checked(source.with_suffix('.json'), cache / source.with_suffix('.json').name)
        hashes = {}
        for name in WATER_FILES:
            src = OLD / 'homes' / home / name
            if src.exists():
                hashes[name] = copy_checked(src, RUN / 'homes' / home / name)
        assert {'water-request-minute.npz', 'water-events.csv', 'water-daily.csv', 'water-generation.json'} <= set(hashes)
        receipt = {'home_id': home, 'fixture_requests_reused_without_change': True,
                   'water_parameter_fields_checked': fields, 'resident_and_school_records_equal': True,
                   'source_run': str(OLD.relative_to(ROOT)), 'source_npz_sha256': source_hash,
                   'water_files_sha256': hashes,
                   'note': 'Original water provenance remains intact. Current thermal equipment/model metadata is held in the new frozen records and gas provenance.'}
        (RUN / 'homes' / home / 'water-reuse.json').write_text(json.dumps(receipt, indent=2) + '\n')
        reports.append(receipt)
    for name in ['occupancy.npy', 'occupancy.json', 'indoor.npy', 'indoor.json']:
        src = OLD / 'input-cache' / name
        if src.exists():
            copy_checked(src, cache / name)
    result = {'home_count': len(reports), 'homes': reports,
              'record_sha256': sha(cache / 'records.json'),
              'previous_records_sha256': sha(OLD / 'input-cache/records.json'),
              'old_run_modified': False, 'preparer_sha256': sha(Path(__file__))}
    (RUN / 'input-reuse-proof.json').write_text(json.dumps(result, indent=2) + '\n')
    print('Prepared unchanged fixture/native sources for all 56 stratified homes.')


if __name__ == '__main__':
    prepare()
