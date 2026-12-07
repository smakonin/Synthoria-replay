"""Rebuild selected products under an empty scratch directory and compare every listed file."""
import argparse
import csv
import gzip
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
import platform
import subprocess
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[2]
RELEASE=ROOT/'final_dataset'
sys.path[:0]=[str(ROOT/d) for d in ('Design','Article/cross-domain','Gas Station','Sawmill')]


def digest(path,compressed=False):
    with (gzip.open(path,'rb') if compressed else path.open('rb')) as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def rebuild(task,out):
    if task=='atlases':
        sys.path.insert(0,str(ROOT/'Design/atlases'))
        import homes
        import facilities
        for atlas in (homes,facilities):
            atlas.OUT=out
            atlas.run()
        import electricity_service
        electricity_service.run(out)
        return RELEASE,[out/name for name in ('synthoria-facility-layouts.pdf','synthoria-electricity-service.pdf','synthoria-home-floor-plans.pdf')]
    if task=='mill-donor':
        import generate_faux_mill as mill
        mill.generate(out)
        return ROOT/'Sawmill/Generated', sorted(p for p in out.iterdir() if p.suffix in ('.csv','.gz'))
    if task=='station-ev-donor':
        import shutil
        script=ROOT/'Gas Station/generate_minutes.py'
        shutil.copy2(script,out/script.name)
        (out/'SolarPlus-Optimizer-main').symlink_to(script.parent/'SolarPlus-Optimizer-main',target_is_directory=True)
        subprocess.run([sys.executable,str(out/script.name)],check=True)
        return script.parent,sorted(p for p in (out/'Generated').iterdir() if p.suffix in ('.csv','.gz'))
    if task=='lawn':
        import generate_lawn_water as l
        l.OUT=out
        l.generate()
        return RELEASE/'lawn-water', sorted(out.iterdir())
    if task=='station-ev':
        for script,extra in [('align_fixed_facilities.py',[]),('fixed_quarter_hour_energy.py',['--source-dir',str(out)])]:
            subprocess.run([sys.executable,str(ROOT/'Gas Station'/script),'--output-dir',str(out),*extra],check=True)
        return RELEASE/'facilities-fixed',sorted(out.glob('*.csv'))
    if task=='frozen-H01':
        import shutil
        from tempfile import TemporaryDirectory
        frozen=ROOT/'.private/native-household-run/original-source'
        pilot=Path('Article/pilot/2026-12-04-households')
        with TemporaryDirectory(dir=out.parent) as work:
            tree=Path(work)
            (tree/pilot).mkdir(parents=True)
            for entry in (ROOT/pilot).iterdir():
                if entry.name=='__pycache__':continue
                dst=tree/pilot/entry.name
                source=frozen/pilot/entry.name
                if source.is_file():shutil.copy2(source,dst)
                else:dst.symlink_to(entry,target_is_directory=entry.is_dir())
            (tree/'.private').symlink_to(ROOT/'.private',target_is_directory=True)
            (tree/'final_dataset').mkdir()
            for entry in RELEASE.iterdir():
                original=frozen/'final_dataset'/entry.name
                (tree/'final_dataset'/entry.name).symlink_to(original if original.exists() else entry)
            out.rmdir()
            subprocess.run([sys.executable,str(tree/pilot/'generate_household_loads.py'),'--home','SYN-H01','--days','1096','--output',str(out)],check=True)
        return ROOT/'.private/native-household-run/H01',sorted((out/'SYN-H01').iterdir())
    if task=='native-H01':
        out.rmdir()  # The native generator requires a fresh output path.
        script=ROOT/'Article/pilot/2026-12-04-households/generate_household_loads.py'
        subprocess.run([sys.executable,str(script),'--home','SYN-H01','--days','1096','--output',str(out)],check=True)
        return ROOT/'.private/native-household-run/H01',sorted((out/'SYN-H01').iterdir())
    if task=='scenario':
        import export_scenario_inputs as s
        s.OUT=out
        s.pairs()
        s.calendar()
        s.weather()
        return RELEASE/'scenario-inputs', sorted(out.glob('*.csv'))
    if task=='network-cases':
        import export_scenario_inputs as s
        s.OUT=out
        import export_static_snapshots
        export_static_snapshots.export()
        return RELEASE/'scenario-inputs', sorted(out.glob('*.csv'))
    if task=='registers':
        import normalize_release_registers as r
        for n in r.ORIGINALS:
            link=out/n
            link.parent.mkdir(parents=True,exist_ok=True)
            link.symlink_to(RELEASE/n)
            r.check_or_write(n,out,False)
            r.check_or_write(n,out,True)
        return RELEASE, sorted((out/r.PREFIX).rglob('*.csv'))
    if task=='residents':
        import export_resident_products as r
        r.generate(out)
        return RELEASE/'residents', sorted(out.rglob('*.csv'))
    if task=='bills':
        import township_bills as b
        production=ROOT/'.private/stratified-utilities-run'
        records=b.load_records(production/'input-cache/records.json')
        b.generate(b.HOMES,production/'homes',out,records,out/'daily-cache')
        return RELEASE/'household-utility-bills',sorted(out.glob('*.csv'))
    if task=='water-gas-H01':
        import numpy as np
        from township_water import generate_home as water
        from stratified_gas import generate_home as gas
        production=ROOT/'.private/stratified-utilities-run'
        cache=production/'input-cache';home='SYN-H01'
        record=json.loads((cache/'records.json').read_text())[home]
        target=out/'homes'/home;target.mkdir(parents=True)
        occupancy=np.load(cache/'occupancy.npy',mmap_mode='r')[:,0]
        water(home,target,record=record,occupancy=occupancy,
              source_hashes={'frozen_workbook':digest(cache/'Synthoria Home Inputs.xlsx'),
                             'occupancy':json.loads((cache/'occupancy.json').read_text())['source_sha256']})
        gas(home,target,record,cache/(home+'-gas-source.npz'),target/'water-request-minute.npz',
            assignment_path=cache/'heating-efficiency-assignments.json')
        return production, sorted(p for p in target.iterdir() if p.suffix in ('.npz','.csv'))
    if task=='station-utilities':
        import generate_water_gas as g
        original=g.OUT
        (out/'grasshoppers-minute.csv').symlink_to(original/'grasshoppers-minute.csv')
        g.OUT=out
        g.FILE=out/g.FILE.name
        g.generate()
        return original,[g.FILE]
    if task=='mill':
        import align_fixed_clock as m
        m.generate(out)
        return RELEASE/'facilities-fixed',[out/k for k in (m.MINUTE,m.QUARTER,m.ENERGY)]
    raise ValueError(task)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('product',choices=('atlases','frozen-H01','mill-donor','station-ev-donor','native-H01','lawn','station-ev','scenario','network-cases','registers','residents','bills','water-gas-H01','station-utilities','mill'))
    parser.add_argument('scratch',type=Path)
    args=parser.parse_args()
    out=args.scratch.resolve()/args.product
    out.mkdir(exist_ok=False,parents=True)
    original,files=rebuild(args.product,out)
    assert files
    comparisons={}
    for path in files:
        name=path.relative_to(out)
        ref=original/name
        packed=not ref.exists() and ref.with_suffix(ref.suffix+'.gz').exists()
        if packed: ref=ref.with_suffix(ref.suffix+'.gz')
        first,second=digest(path),digest(ref)
        row={'reference':ref.relative_to(ROOT).as_posix(),'generated_sha256':first,'reference_sha256':second,'byte_match':first==second}
        if first!=second and path.suffix=='.gz':
            row['decompressed_match']=digest(path,True)==digest(ref,True)
        if packed: row['decompressed_match']=first==digest(ref,True)
        comparisons[str(name)]=row
    packages={}
    for pkg in ('numpy','pandas','h5py','tables','torch','scipy','openpyxl','matplotlib','reportlab','pypdf'):
        try:packages[pkg]=version(pkg)
        except PackageNotFoundError:pass
    receipt=dict(product=args.product,python=platform.python_version(),platform=platform.platform(),packages=packages,files=comparisons)
    (out/'replay-result.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print(args.product,len(files),sum(r['byte_match'] for r in comparisons.values()),flush=True)
    return int(any(not (r['byte_match'] or r.get('decompressed_match')) for r in comparisons.values()))


if __name__=='__main__':
    sys.exit(main())
