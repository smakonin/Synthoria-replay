"""Verify extracted payload, then exercise H01 and the network solver offline."""
import argparse
import gzip
import hashlib
from importlib import metadata
import json
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
PILOT = Path('Article/pilot/2026-12-04-households')


def digest(path):
    with (gzip.open(path,'rb') if path.name=='minute.csv.gz' else path.open('rb')) as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def test(work):
    if sys.prefix == sys.base_prefix or sys.version_info[:3] != (3,12,14):
        raise SystemExit('Use a fresh CPython 3.12.14 virtual environment.')
    work.mkdir(parents=True,exist_ok=False)
    manifest = json.loads((ROOT/'bundle-manifest.json').read_text())
    for name,expected in manifest['files'].items():
        with (ROOT/name).open('rb') as stream:
            if hashlib.file_digest(stream,'sha256').hexdigest()!=expected:
                raise ValueError(name)
    site = Path(sysconfig.get_path('purelib'))
    for item in (ROOT/'runtime').iterdir():
        target = site/item.name
        if item.is_dir():
            shutil.copytree(item,target)
        else:
            shutil.copy2(item,target)
    packages = {name:metadata.version(name) for name in manifest['packages']}
    if packages != manifest['packages']:
        raise ValueError(packages)
    # Construct production layout without modifying the verified extraction.
    tree = work/'project'
    pilot = tree/PILOT
    shutil.copytree(ROOT/PILOT,pilot)
    frozen = ROOT/'.private/native-household-run/original-source'
    shutil.copytree(frozen/PILOT,pilot,dirs_exist_ok=True)
    shutil.copytree(ROOT/'.private/precipitation-coverage',tree/'.private/precipitation-coverage')
    (tree/'final_dataset').mkdir()
    for name in ('household-lighting-fixtures.csv','pv-initial-snow-cover-2015.csv','Synthoria Home Inputs.xlsx'):
        source = frozen/'final_dataset'/name
        shutil.copy2(source if source.exists() else ROOT/'final_dataset'/name,tree/'final_dataset'/name)
    engine = work/'engine'
    subprocess.run(['c++','-O3','-std=c++17',str(ROOT/'Substation/minute_power_flow.cpp'),'-o',engine],check=True)
    net = ROOT/'test-inputs'
    subprocess.run([engine,net/'NETWORK.txt',net/'LOADS.bin',work/'SERIES.bin',work/'VOLTAGES.bin','0'],check=True,cwd=work)
    ref = json.loads((HERE.parent/'results.json').read_text())['tests']['network-week']
    grid = {name:digest(work/name) for name in ref['results_sha256']}
    if digest(net/'LOADS.bin') != ref['input_prefix_sha256'] or grid != ref['results_sha256']:
        raise ValueError(grid)
    subprocess.run([sys.executable,'-E','-s',pilot/'generate_household_loads.py','--home','SYN-H01',
                    '--days','1096','--hue',ROOT/'donors/HUE','--output',work/'native'],check=True,cwd=work)
    home = {}
    for line in (HERE/'h01-reference.txt').read_text().splitlines():
        expected,name = line.split()
        home[name] = digest(work/'native/SYN-H01'/name)
        if home[name] != expected:
            raise ValueError(name)
    receipt = dict(platform=sysconfig.get_platform(),python=sys.version,packages=packages,
                   verified_members=len(manifest['files']),compiler=subprocess.check_output(['c++','--version'],text=True).splitlines()[0],
                   network_minutes=ref['minutes'],network_sha256=grid,home='SYN-H01',days=1096,home_content_sha256=home)
    (work/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('work',type=Path)
    test(parser.parse_args().work.resolve())
