"""Clean DS25 replay of all 56 adopted water/gas histories from frozen inputs.

Boundary: already-issued native electrical/events, occupancy/indoor, inlet and
irrigation inputs. No production fixture requests, gas outputs, utility daily
cache or bills are copied into the calculation tree. This is not a fresh native
electricity/weather/population replay. Outputs remain under a new scratch root.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from importlib.metadata import PackageNotFoundError, version
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[2]
DEFAULT_WORK=ROOT/'.private/ds25-stratified-clean-replay'
PILOT=Path('Article/pilot/2026-12-04-households')
CROSS=Path('Article/cross-domain')
HOMES=[f'SYN-H{i:02d}' for i in range(1,57)]
os.environ.setdefault('OMP_NUM_THREADS','1')
os.environ.setdefault('OPENBLAS_NUM_THREADS','1')


def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def write_json(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name('.'+path.name+'.partial')
    temporary.write_text(json.dumps(data,indent=2,ensure_ascii=False,allow_nan=False)+'\n')
    temporary.replace(path)


def environment():
    packages={}
    for name in ('numpy','pandas','openpyxl','scipy','matplotlib'):
        try:packages[name]=version(name)
        except PackageNotFoundError:pass
    return {'python':platform.python_version(),'executable':sys.executable,
            'platform':platform.platform(),'packages':packages,
            'openpyxl_fallback':'Bundled primary-runtime pure-Python package path if absent from the selected interpreter.'}


def input_files():
    """Explicit source closure; utility outputs are absent except a labelled test reference."""
    files=[]
    def add(source,target=None,role='source_code'):
        source=Path(source);files.append((source,Path(target) if target else source,role))
    for p in sorted((ROOT/CROSS).glob('*')):
        if p.suffix in ('.py','.c') or p.name in ('production-stratified-schema.json','production-stratified-methods.txt'):
            add(p.relative_to(ROOT))
    for p in sorted((ROOT/CROSS/'rates').iterdir()):
        if p.is_file():add(p.relative_to(ROOT),role='dated_tariff_input')
    add(CROSS/'H05/boiler-assignment.json',role='synthetic_equipment_assignment')
    add(CROSS/'H05/utility-bills.csv',role='comparison_only_H05_electricity_water_reference')
    for p in sorted((ROOT/PILOT).rglob('*.py')):
        if '__pycache__' not in p.parts:add(p.relative_to(ROOT))
    add(PILOT/'inputs-audit-households.json',role='frozen_routine_calendar')
    for n in ('freshwater-system.md','western_gas_model.py','western-gas-rates.csv','ccid-water-rates.csv','proposed-parcel-lawn-areas.csv'):
        add(Path('Design')/n,role='design_or_tariff_input')
    add(Path(__file__).relative_to(ROOT))
    for n in ('replay_stratified_bills.py','compare_stratified_bills.py'):
        p=Path('Design/replay')/n
        if (ROOT/p).exists():add(p)
    frozen=Path('.private/stratified-utilities-run/input-cache')
    for n in ('Synthoria Home Inputs.xlsx','records.json','heating-efficiency-assignments.json','heating-efficiency-assignments.csv','metadata-upgrade-proof.json'):
        add(frozen/n,role='frozen_approved_configuration')
    add(frozen/'Synthoria Home Inputs.xlsx',Path('final_dataset/Synthoria Home Inputs.xlsx'),'frozen_approved_configuration')
    for n in ('household-indoor-temperature-minute.csv','household-occupancy-minute.csv','household-cold-water-inlet-daily.csv'):
        add(Path('final_dataset')/n,role='issued_upstream_state_or_inlet')
    for n in ('parcel-minute-litres.csv.gz','sprinkling-events.csv','castlegar-daily-rain.csv'):
        add(Path('final_dataset/lawn-water')/n,role='issued_upstream_irrigation')
    for home in HOMES:
        native=Path(f'.private/native-household-run/H{int(home[-2:]):02d}')/home
        for n in ('minute.csv.gz','appliances.json','meals.json'):
            add(native/n,role='issued_upstream_native_electricity_or_activity')
        add(Path('final_dataset/household-electricity')/(home+'-quarter-hour-energy.csv'),role='issued_upstream_electricity_billing_input')
    targets=[str(t) for _,t,_ in files]
    assert len(targets)==len(set(targets))
    return files


def freeze(work):
    if work.exists():raise FileExistsError('A clean replay requires a new work directory: '+str(work))
    work.mkdir(parents=True)
    start=time.monotonic();manifest=[]
    for source,target,role in input_files():
        original=ROOT/source;destination=work/target
        if not original.is_file():raise FileNotFoundError(original)
        before=sha(original);destination.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(original,destination)
        if sha(destination)!=before or sha(original)!=before:
            raise RuntimeError('Source changed during freeze: '+str(source))
        manifest.append({'source':str(source),'snapshot':str(target),'role':role,
                         'bytes':destination.stat().st_size,'sha256':before})
    # Source compilation must happen in the fresh tree, not reuse a host binary.
    assert not list((work/CROSS).glob('*.dylib'))
    report={'scope':__doc__.strip(),'work_root':str(work),'homes':HOMES,
            'no_production_water_gas_or_bill_calculation_outputs_copied':True,
            'comparison_only_reference':'Article/cross-domain/H05/utility-bills.csv; used solely by unchanged H05 electricity/water parity assertions, never as a demand/charge calculation input.',
            'environment':environment(),'files':manifest,'freeze_seconds':time.monotonic()-start,
            'driver_sha256':sha(Path(__file__))}
    write_json(work/'replay-inputs.json',report)
    print(json.dumps({'phase':'freeze','files':len(manifest),'bytes':sum(x['bytes'] for x in manifest),'seconds':report['freeze_seconds']}),flush=True)
    return report


def verified_snapshot(work):
    report=json.loads((work/'replay-inputs.json').read_text())
    for item in report['files']:
        path=work/item['snapshot']
        if not path.is_file() or sha(path)!=item['sha256']:
            raise RuntimeError('Frozen replay input changed: '+item['snapshot'])
    return report


def compile_frozen_engine(work):
    """Compile the copied production C once before any home workers start."""
    cross=work/CROSS
    binary=cross/'production-stratified-thermal.dylib'
    if binary.exists():
        raise FileExistsError('A clean preparation requires an absent compiled engine: '+str(binary))
    sys.path.insert(0,str(cross))
    import production_stratified_tank as tank
    if Path(tank.__file__).resolve()!=cross/'production_stratified_tank.py':
        raise RuntimeError('The thermal binding was not imported from the frozen replay tree')
    tank.engine()
    compiler=shutil.which('clang')
    report={'source':str(cross/'production-stratified-thermal.c'),
        'binding':str(cross/'production_stratified_tank.py'),'binary':str(binary),
        'source_sha256':sha(cross/'production-stratified-thermal.c'),
        'binding_sha256':sha(cross/'production_stratified_tank.py'),
        'binary_sha256':sha(binary),'compiler':compiler,
        'compiler_version':subprocess.run([compiler,'--version'],check=True,capture_output=True,text=True).stdout,
        'compile_flags':['-O3','-std=c11','-shared','-fPIC','-fno-fast-math','-ffp-contract=off'],
        'mode':'Sequential fresh compilation in prepare before any home workers start.'}
    write_json(work/'replay-compiler.json',report)
    return report


def prepare(work):
    cache=work/'.private/stratified-utilities-run/input-cache'
    if any(cache.glob('*.npy')) or any(cache.glob('*-gas-source.npz')):
        raise FileExistsError('The clean preparation phase refuses existing derived input caches')
    compile_frozen_engine(work)
    sys.path.insert(0,str(work/CROSS))
    import prepare_township_inputs as prep
    assert prep.ROOT==work
    prep.CACHE=cache
    start=time.monotonic()
    prep.matrix('household-indoor-temperature-minute.csv','indoor.npy','float64')
    prep.matrix('household-occupancy-minute.csv','occupancy.npy','uint8')
    records=json.loads((cache/'records.json').read_text());assert sorted(records)==HOMES
    write_json(work/'replay-preparation.json',{'homes':HOMES,'derived_matrices_rebuilt_from_frozen_CSVs':True,
        'occupancy_source_sha256':sha(work/'final_dataset/household-occupancy-minute.csv'),
        'indoor_source_sha256':sha(work/'final_dataset/household-indoor-temperature-minute.csv'),
        'seconds':time.monotonic()-start})
    print(json.dumps({'phase':'prepare','homes':56,'seconds':time.monotonic()-start}),flush=True)


def home_job(job):
    work,home=job;work=Path(work)
    sys.path.insert(0,str(work/CROSS))
    import numpy as np
    import prepare_township_inputs as prep
    from township_water import generate_home as water
    from stratified_gas import generate_home as gas
    start=time.monotonic();run=work/'.private/stratified-utilities-run';cache=run/'input-cache'
    prep.CACHE=cache
    target=run/'homes'/home
    if target.exists():raise FileExistsError('A clean home replay refuses existing output: '+str(target))
    records=json.loads((cache/'records.json').read_text());record=records[home]
    prep.extract_native(home)
    occupancy=np.load(cache/'occupancy.npy',mmap_mode='r')[:,int(home[-2:])-1]
    hashes={'final_dataset/Synthoria Home Inputs.xlsx':sha(cache/'Synthoria Home Inputs.xlsx'),
            'final_dataset/household-occupancy-minute.csv':sha(work/'final_dataset/household-occupancy-minute.csv')}
    water(home,target,record=record,occupancy=occupancy,source_hashes=hashes)
    gas(home,target,record,cache/(home+'-gas-source.npz'),target/'water-request-minute.npz',
        assignment_path=cache/'heating-efficiency-assignments.json')
    # Exporter provenance filename retained, with truthful regeneration semantics.
    write_json(target/'water-reuse.json',{'home_id':home,'fixture_requests_reused_without_change':False,
        'fixture_requests_regenerated_from_frozen_native_events_and_routines':True,
        'source_npz_sha256':sha(cache/(home+'-gas-source.npz')),
        'water_files_sha256':{p.name:sha(p) for p in target.iterdir() if p.name.startswith(('water-','shower-','toilet-','bath-')) and p.suffix in ('.csv','.npz')},
        'note':'No production water requests or gas outputs were copied; this clean replay regenerated them.'})
    # The public exporter requires a completed-home guard. Include stable source hashes.
    write_json(target/'run-complete.json',{'home_id':home,'clean_replay':True,'water_regenerated':True,'gas_regenerated':True,
        'water_npz_sha256':sha(target/'water-request-minute.npz'),'gas_npz_sha256':sha(target/'gas-results.npz'),
        'source_sha256':sha(cache/(home+'-gas-source.npz')),'seconds':time.monotonic()-start})
    return {'home_id':home,'seconds':time.monotonic()-start,
            'water_request_sha256':sha(target/'water-request-minute.npz'),
            'gas_results_sha256':sha(target/'gas-results.npz')}


def generate(work,workers,homes):
    if not (work/'replay-preparation.json').exists():raise ValueError('Prepare fresh upstream source matrices first')
    start=time.monotonic();results=[]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures={pool.submit(home_job,(str(work),home)):home for home in homes}
        for future in as_completed(futures):
            row=future.result();results.append(row)
            print(json.dumps({'phase':'home','complete':len(results),'of':len(homes),**row}),flush=True)
    verified_snapshot(work)
    report={'phase':'water_and_stratified_gas','homes':sorted(results,key=lambda r:r['home_id']),
        'home_count':len(results),'full_three_year_minutes_per_home':1578240,
        'all_water_and_gas_regenerated':True,'frozen_inputs_unchanged_after_generation':True,
        'upstream_boundary':'Issued native electrical/events, occupancy/indoor, cold-inlet and irrigation inputs. No fresh native electrical/weather/population generation is claimed.',
        'environment':environment(),'input_manifest_sha256':sha(work/'replay-inputs.json'),
        'driver_sha256':sha(Path(__file__)),'seconds':time.monotonic()-start}
    write_json(work/'replay-water-gas.json',report)
    print(json.dumps({'phase':'complete','homes':len(results),'seconds':report['seconds']}),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work',type=Path,default=DEFAULT_WORK)
    parser.add_argument('--workers',type=int,default=4)
    parser.add_argument('--phase',choices=('all','freeze','prepare','generate'),default='all')
    parser.add_argument('--homes',nargs='*')
    args=parser.parse_args();work=args.work.resolve();homes=args.homes or HOMES
    assert set(homes)<=set(HOMES) and len(set(homes))==len(homes)
    if args.phase in ('all','freeze'):freeze(work)
    else:verified_snapshot(work)
    if args.phase in ('all','prepare'):prepare(work)
    if args.phase in ('all','generate'):generate(work,args.workers,homes)


if __name__=='__main__':main()
