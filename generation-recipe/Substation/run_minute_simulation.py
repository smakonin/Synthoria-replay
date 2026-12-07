"""Reproduce the three-year West Hydro simulation in a new release directory."""
import argparse
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent


def run(args):
    destination = args.output_dir.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    scratch = args.scratch_dir
    if scratch:
        scratch.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(f'Choose a new output directory for this run: {destination}')
    with TemporaryDirectory(prefix='hydro-minute-', dir=scratch) as work, \
         TemporaryDirectory(prefix='.hydro-release-', dir=destination.parent) as staging:
        work = Path(work)
        release = Path(staging) / '2015-2017'
        inputs = work / 'LOADS.bin'
        series = work / 'SERIES.bin'
        volts = work / 'VOLTAGES.bin'
        config = work / 'NETWORK.txt'
        engine = work / 'minute_engine'
        fixed = args.released_homes
        prepare = [HERE/'prepare_fixed_minute_inputs.py'] if fixed else [
            HERE/'prepare_minute_inputs.py', '--hue-dir', args.hue_dir]
        subprocess.run([sys.executable, *prepare, '--output-dir', work], check=True)
        if fixed:
            subprocess.run([args.package_python, HERE/'prepare_fixed_minute_inputs.py',
                            '--check-household-hdf5', '--output-dir', work], check=True)
        spec = work/'ratings.txt'
        subprocess.run([sys.executable, HERE/'prepare_minute_network.py', config,
                        *(['--rating-spec',spec] if fixed else [])], check=True)
        subprocess.run([args.cxx, '-O3', '-std=c++17', HERE/'minute_power_flow.cpp',
                        '-o', engine], check=True)
        if not fixed:
            subprocess.run([sys.executable, HERE/'validate_minute_engine.py', engine, inputs], check=True)
        subprocess.run([engine, config, inputs, series, volts,
                        *(['0',spec,work/'rating-results.csv'] if fixed else [])], check=True)
        reference = ['--reference-exceptions', args.reference_exceptions] if args.reference_exceptions else []
        subprocess.run([sys.executable, HERE/'verify_minute_engine.py', '--work-dir', work, *reference], check=True)
        pack = [HERE/'package_minute_simulation.py']
        if fixed:
            writer = work/'csv_writer'
            subprocess.run([args.cxx, '-O3', '-std=c++17', HERE/'write_fixed_minute_csv.cpp',
                            '-o', writer], check=True)
            pack = [HERE/'package_fixed_network.py', '--csv-writer', writer]
        subprocess.run([args.package_python, *pack, '--work-dir', work, '--output-dir', release], check=True)
        release.rename(destination)
    print(f'Published checked simulation to {destination}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    scenario = parser.add_mutually_exclusive_group(required=True)
    scenario.add_argument('--hue-dir', type=Path, help='Historical hourly HUE proxy scenario')
    scenario.add_argument('--released-homes', action='store_true',
                          help='Use released signed minute meters and fixed-standard-time facility profiles')
    parser.add_argument('--output-dir', type=Path, required=True, help='New release directory')
    parser.add_argument('--scratch-dir', type=Path, help='Parent directory for temporary binary work files')
    parser.add_argument('--reference-exceptions', type=Path, help='Previous voltage exceptions to include in the independent solve')
    parser.add_argument('--package-python', default=sys.executable,
                        help='Python with h5py, NumPy and pandas; the fixed-clock release also requires PyTables and NILMTK')
    parser.add_argument('--cxx', default=os.environ.get('CXX', 'c++'), help='C++17 compiler')
    run(parser.parse_args())
