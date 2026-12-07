"""Snapshot pinned archive libraries or install the snapshot and verify H01 meters."""
import argparse
import csv
import hashlib
from importlib import metadata
import json
from pathlib import Path
import subprocess
import sys
import sysconfig
import zipfile


def build(dest):
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
    # Preserve active dependency extras while walking the installed requirements.
    pending = [(n,'') for n in ('nilmtk','tables','h5py','hdf5plugin','setuptools')]
    seen = set()
    paths = {}
    versions = {}
    while pending:
        name,extra = pending.pop()
        key = canonicalize_name(name),extra
        if key in seen: continue
        seen.add(key)
        dist = metadata.distribution(name)
        versions[key[0]] = dist.version
        for member in dist.files or []:
            if '..' not in member.parts and '__pycache__' not in member.parts and member.suffix != '.pyc':
                paths[str(member)] = Path(dist.locate_file(member))
        for item in dist.requires or []:
            req = Requirement(item)
            if req.marker and not req.marker.evaluate({'extra':extra}): continue
            pending.extend((req.name,e) for e in ({''}|req.extras))
    # The nose wheel omits notices present in the matching source distribution.
    if versions.get('nose') == '1.3.7':
        for filename in ('lgpl.txt', 'copyright.rst'):
            notice = Path(__file__).with_name('notices') / 'nose-1.3.7' / filename
            paths[f'nose-1.3.7.dist-info/licenses/{filename}'] = notice
            paths[f'notices/nose-1.3.7/{filename}'] = notice
    with zipfile.ZipFile(dest,'x',zipfile.ZIP_DEFLATED,compresslevel=1) as z:
        sums = {}
        for name,path in sorted(paths.items()):
            data = path.read_bytes()
            sums[name] = hashlib.sha256(data).hexdigest()
            z.writestr(name,data)
        z.write(Path(__file__), 'archive_runtime.py')
        z.writestr('archive-runtime.json',json.dumps(dict(packages=versions,files=sums),indent=2))


def install_and_test(archive,root,work):
    if sys.prefix==sys.base_prefix or sys.version_info[:3]!=(3,12,14):
        raise SystemExit('Use the fresh native replay venv on macOS arm64.')
    site = Path(sysconfig.get_path('purelib')).resolve()
    with zipfile.ZipFile(archive) as z:
        manifest = json.loads(z.read('archive-runtime.json'))
        for name,expected in manifest['files'].items():
            target = site/name
            if not target.resolve().is_relative_to(site): raise ValueError(name)
            data = z.read(name)
            if hashlib.sha256(data).hexdigest()!=expected: raise ValueError(name)
            if target.exists():
                if target.read_bytes()!=data: raise ValueError(f'Conflicting installed file {name}')
            else:
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_bytes(data)
    src=work/'source'
    src.mkdir()
    (src/'H01').symlink_to(work/'native',target_is_directory=True)
    stage=work/'meters'
    subprocess.run([sys.executable,'-E','-s',root/'Article/pilot/2026-12-04-households/package_household_meters.py',
                    src,stage,root/'.private/native-household-stage/synthoria.h5','--home','1'],check=True)
    with (root/'final_dataset/household-electricity/file-inventory.csv').open() as stream:
        expected={r['file']:r['sha256'] for r in csv.DictReader(stream) if r['home']=='SYN-H01'}
    if len(expected)!=2: raise ValueError(expected)
    for name,sha in expected.items():
        with (stage/'household-electricity'/name).open('rb') as data:
            if hashlib.file_digest(data,'sha256').hexdigest()!=sha: raise ValueError(name)
    (work/'archive-runtime-receipt.json').write_text(json.dumps(dict(packages=manifest['packages'],matching_csv=expected,
                  nilmtk_readback_groups=2,series_per_group=27),indent=2)+'\n')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['build','test'])
    p.add_argument('archive',type=Path)
    p.add_argument('--root',type=Path)
    p.add_argument('--work',type=Path)
    a=p.parse_args()
    if a.action=='build': build(a.archive)
    else: install_and_test(a.archive,a.root.resolve(),a.work.resolve())
