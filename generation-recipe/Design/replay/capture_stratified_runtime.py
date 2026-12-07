"""Capture frozen utility-replay runtime provenance before assembling receipts.

Run with the same Python interpreter as replay_stratified_utilities.py. This
post-generation import probe does not regenerate demand or overwrite receipts.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import platform
import sys

ROOT=Path(__file__).resolve().parents[2]
DRIVER=Path('Design/replay/replay_stratified_utilities.py')
WATER=Path('Article/cross-domain/township_water.py')


def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def read(path):return json.loads(Path(path).read_text())


def display(path):
    try:return str(Path(path).relative_to(ROOT))
    except ValueError:return str(path)


def write_new(path,value):
    # Exclusive creation protects previously hash-bound provenance receipts.
    with Path(path).open('x') as f:
        f.write(json.dumps(value,indent=2,ensure_ascii=False,allow_nan=False)+'\n')


def capture(work):
    work=Path(work).resolve()
    outputs=[work/'replay-runtime.json',work/'replay-driver-version-note.json']
    if any(p.exists() for p in outputs):
        raise FileExistsError('Runtime capture refuses to overwrite existing replay receipts')
    inputs=read(work/'replay-inputs.json');generation=read(work/'replay-water-gas.json')
    compiler=read(work/'replay-compiler.json')
    manifest_sha=sha(work/'replay-inputs.json')
    if generation['input_manifest_sha256']!=manifest_sha:
        raise RuntimeError('Generation is not bound to this input manifest')
    expected={r['snapshot']:r['sha256'] for r in inputs['files']}
    driver_sha=sha(work/DRIVER)
    if not (driver_sha==expected[str(DRIVER)]==inputs['driver_sha256']==generation['driver_sha256']):
        raise RuntimeError('Frozen driver, manifest and executed-generation hashes differ')
    if sha(work/WATER)!=expected[str(WATER)]:
        raise RuntimeError('The frozen water module differs from its input manifest')
    recorded=generation['environment']
    if Path(recorded['executable']).resolve()!=Path(sys.executable).resolve() or recorded['python']!=platform.python_version():
        raise RuntimeError('Run runtime capture with the same Python interpreter as generation')
    available_before=importlib.util.find_spec('openpyxl') is not None
    sys.path.insert(0,str((work/WATER).parent))
    import township_water as water
    import openpyxl
    if Path(water.__file__).resolve()!=work/WATER or water.ROOT!=work:
        raise RuntimeError('The water module was not imported from the frozen replay tree')
    packages={}
    for name in ('numpy','pandas','openpyxl','scipy','matplotlib'):
        try:packages[name]=version(name)
        except PackageNotFoundError:pass
    runtime={'python':platform.python_version(),'executable':sys.executable,
        'platform':platform.platform(),'packages':packages,'openpyxl_module':str(Path(openpyxl.__file__).resolve()),
        'openpyxl_fallback_used_by_probe':not available_before,
        'frozen_water_module':display(work/WATER),'frozen_water_module_sha256':sha(work/WATER),
        'scope':'Post-generation import probe of the frozen water module using the generation interpreter; this records the actual openpyxl import including the copied source fallback, without regenerating data.',
        'thread_environment_observed_in_capture_process':{name:os.environ.get(name) for name in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS')},
        'thread_environment_note':'These are observations in this separate capture process, not measurements inside generation workers.'}
    reusable=ROOT/DRIVER
    reusable_sha=sha(reusable) if reusable.exists() else None
    note={'executed_frozen_driver':display(work/DRIVER),'executed_frozen_driver_sha256':driver_sha,
        'executed_input_manifest_sha256':manifest_sha,'reusable_driver':display(reusable),
        'reusable_driver_sha256':reusable_sha,'executed_and_current_reusable_driver_match':reusable_sha==driver_sha,
        'frozen_driver_manifest_and_generation_binding_verified':True,
        'change_after_completed_run':'This capture does not alter the executed frozen driver or input manifest. The reusable-driver hash above is observed at capture time; the executed-generation hash remains authoritative.',
        'actual_run_compilation':compiler['mode'],
        'metadata_capture_code':display(Path(__file__).resolve()),'metadata_capture_code_sha256':sha(Path(__file__)),
        'metadata_capture_scope':'Separate post-generation provenance probe, not a computational input or a new simulation run.'}
    write_new(outputs[0],runtime);write_new(outputs[1],note)
    return {'runtime':display(outputs[0]),'driver_version_note':display(outputs[1]),
        'executed_frozen_driver_sha256':driver_sha,'openpyxl_fallback_used_by_probe':not available_before}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--work',type=Path,required=True)
    args=p.parse_args();print(json.dumps(capture(args.work),indent=2))


if __name__=='__main__':main()
