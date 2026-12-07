"""Verify a DS22 combined archive against the release CSVs and write one evidence record."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import warnings

import h5py
from nilmtk import DataSet
import pandas as pd

from build_combined_archive import RELEASE, ROOT, read_metadata, sha256

REGISTERS = ('F1 mill load connections.csv', 'F1 service connections.csv',
             'F2 service connections.csv', 'West Hydro station connections.csv',
             'feeder-customers.csv', 'service-transformer-ratings.csv')


def check_structure(archive, release):
    registers = {}
    with h5py.File(archive) as hdf:
        for name in REGISTERS:
            data = (release/name).read_bytes()
            attr = 'network_' + Path(name).stem.replace(' ', '_').replace('-', '_')
            if bytes(hdf.attrs[attr]) != data:
                raise ValueError(f'Embedded network register differs: {name}')
            registers[name] = hashlib.sha256(data).hexdigest()
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', message="Building .* has an empty 'appliances' list.")
        ds = DataSet(str(archive))
    try:
        if set(ds.buildings) != set(range(1,182)) or ds.metadata['timezone'] != 'Etc/GMT+8':
            raise ValueError('Combined building IDs or clock differ')
        total = sum(len(b.elec.meters) for b in ds.buildings.values())
        if total != 3328:
            raise ValueError(f'Unexpected meter table count: {total}')
        # Request summer midnight on the dataset's local clock via the public NILMTK API.
        ds.set_window(start='2016-07-01 00:00', end='2016-07-01 00:02')
        expected = pd.date_range('2016-07-01T08:00Z', periods=2, freq='min')
        for b in (1, 2, 3, 8, 120, 121, 122, 123, 179, 180, 181):
            meter = ds.buildings[b].elec[1]
            block = pd.concat(meter.load(columns=meter.available_columns()))
            if not block.index.equals(expected):
                raise ValueError(f'Local time query returned a wrong UTC window for building {b}')
        control = ds.metadata['station_voltage_control']
    finally:
        ds.store.close()
    return dict(building_groups=181, electrical_series=total, station_control=control,
                network_register_sha256=registers, local_window_probe='2016-07-01 00:00–00:02 fixed local returned 08:00 and 08:01 UTC')


def consolidate(archive, release, results, expected_digest):
    layout = check_structure(archive, release)
    parts = {name:json.loads((results/f'ds22-{name}-validation.json').read_text())
             for name in ('facility','network','household')}
    observed = [parts['facility']['electrical_values_checked'], parts['network']['sample_values_checked'],
                parts['household']['sample_values_checked']]
    expected_home = (parts['household'].get('applicable_channels', 56 * 27) * (1578240 + 105216))
    if observed != [30933504, 413498880, expected_home]:
        raise ValueError(f'Incomplete direct comparison: {observed}')
    if sha256(archive) != expected_digest:
        raise ValueError('Archive changed during verification')
    return dict(release='DS22', archive='synthoria.h5', sha256=expected_digest,
                bytes=archive.stat().st_size, first_utc='2015-01-01T08:00:00Z',
                exclusive_end_utc='2018-01-01T08:00:00Z', local_timezone='Etc/GMT+8',
                interval_start_utc=True, **layout, electrical_values_compared_with_csv=sum(observed), **parts)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--archive', type=Path, required=True)
    p.add_argument('--release', type=Path, default=RELEASE)
    p.add_argument('--approved-csv-dir', type=Path, help='Approved per-house start-of-minute power and quarter-hour energy CSVs')
    p.add_argument('--previous', type=Path, help='Archive with original household building metadata')
    p.add_argument('--workers', type=int, default=4)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    a.output.parent.mkdir(parents=True, exist_ok=True)
    before = sha256(a.archive)
    with TemporaryDirectory(dir=a.output.parent) as tmp:
        stage = Path(tmp)
        runs = [
            ('facility', [ROOT/'Design/validate_combined_facilities.py', '--hdf', a.archive, '--release-dir', a.release]),
            ('network', [ROOT/'Substation/validate_combined_network.py', '--archive', a.archive, '--release', a.release/'west-hydro']),
            ('household', [ROOT/'Design/validate_combined_homes.py', '--archive', a.archive, '--source', a.release/'household-electricity',
                           '--workers', str(a.workers), *(['--previous', a.previous] if a.previous else [])])]
        if a.approved_csv_dir is None and read_metadata(a.archive).get('household_power_sampling') == 'start_of_minute':
            a.approved_csv_dir = a.release.parent / 'final_final'
        if a.approved_csv_dir:
            runs[-1] = ('household', [ROOT/'Design/validate_approved_household_hdf.py', '--archive', a.archive,
                                      '--source', a.approved_csv_dir, '--workers', str(a.workers)])
        for name, cmd in runs:
            subprocess.run([sys.executable, *cmd, '--output', stage/f'ds22-{name}-validation.json'], check=True)
        report = consolidate(a.archive, a.release, stage, before)
        temporary = stage/'report.json'
        temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)+'\n')
        temporary.replace(a.output)
    print(f"Verified {report['electrical_values_compared_with_csv']:,} electrical readings in {a.archive}", flush=True)


if __name__ == '__main__':
    main()
