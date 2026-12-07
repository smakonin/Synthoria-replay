"""Assemble DS22 from existing household groups, aligned facility CSVs and the final DS21 archive."""
import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import h5py
import numpy as np
import pandas as pd

from build_fixed_facility_hdf import build_facilities

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / 'final_dataset'
NETWORK_OFFSET = 119


def sha256(path):
    with path.open('rb') as reader:
        return hashlib.file_digest(reader, 'sha256').hexdigest()


def read_metadata(path, key='/'):
    with pd.HDFStore(path, mode='r') as store:
        return store.get_node(key)._v_attrs.metadata


def assemble(base, facilities, release, output):
    network = release / 'west-hydro'
    model = json.loads((network / 'simulation-summary.json').read_text())
    control = model['network_model']['control']
    standalone = network / 'west-hydro.h5'
    if (control['setpoint_v_on_120_base'] != 122.25 or control['half_band_v'] != .75 or
            model['meter_count'] != 59 or model['minutes'] != 1578240 or
            model['voltage_checks']['outside_normal_meter_minutes'] != 0 or
            model['annual_and_entire_period'][-1]['tap_operations'] != 3286 or
            sha256(standalone) != model['files'][standalone.name]['sha256']):
        raise ValueError('West Hydro source must be the verified 122.25 V DS21 release')
    meta = read_metadata(base)
    network_meta = read_metadata(standalone)
    if network_meta['station_voltage_control'] != control:
        raise ValueError('Station controller metadata disagree')
    for source in [read_metadata(facilities), network_meta]:
        for name, definition in source['meter_devices'].items():
            if name in meta['meter_devices'] and meta['meter_devices'][name] != definition:
                raise ValueError(f'Meter definition collision for {name}')
            meta['meter_devices'][name] = definition
    meta.update(timezone='Etc/GMT+8', datetime_local_offset='-08:00', interval_start_timezone='UTC',
                station_voltage_control=control, ds21_summary_sha256=sha256(network/'simulation-summary.json'),
                description='Synthoria 2015–2017 fixed-standard-time combined electrical release. Buildings 1–7 hold facility power and energy, 8–119 household power and energy, and 120–181 the station, feeder and service-voltage results.')
    with h5py.File(output, 'x') as dest, h5py.File(base) as homes, h5py.File(facilities) as sites, h5py.File(standalone) as grid:
        for attr in homes.attrs:
            dest.attrs.create(attr, homes.attrs[attr], dtype=homes.attrs.get_id(attr).dtype)
        if set(sites.keys()) != {f'building{b}' for b in range(1,8)} or set(grid.keys()) != {f'building{b}' for b in range(1,63)}:
            raise ValueError('Unexpected facility or standalone DS21 groups')
        for b in range(1,120):
            src = sites if b < 8 else homes
            src.copy(f'building{b}', dest)
        for b in range(1,63):
            grid.copy(f'building{b}', dest, name=f'building{b + NETWORK_OFFSET}')
        # NILMTK treats every top-level group as a building. Keep ancillary evidence at the station.
        records = dest['building120'].create_group('release_records')
        for name in sorted(set(model['files']) | {'simulation-summary.json'}):
            if name == standalone.name or name.startswith(('west-hydro-power-', 'meter-voltages-')):
                continue
            data = (network / name).read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if name in model['files'] and digest != model['files'][name]['sha256']:
                raise ValueError(f'DS21 input changed: {name}')
            record = records.create_dataset(name, data=np.frombuffer(data, dtype=np.uint8), compression='gzip')
            record.attrs.update(source_path=f'west-hydro/{name}', sha256=digest)
    with pd.HDFStore(output, mode='a') as store:
        store.root._v_attrs.metadata = meta
        for b in range(1,63):
            combined_id = b + NETWORK_OFFSET
            attrs = store.get_node(f'/building{combined_id}')._v_attrs
            record = attrs.metadata
            if record['instance'] != b:
                raise ValueError(f'Unexpected DS21 metadata instance at building {b}')
            record['instance'] = combined_id
            record['ds21_standalone_instance'] = b
            for j, meter in record['elec_meters'].items():
                if meter['data_location'] != f'/building{b}/elec/meter{j}':
                    raise ValueError(f'Unexpected DS21 meter path in building {b}')
                meter['data_location'] = f'/building{combined_id}/elec/meter{j}'
            attrs.metadata = record


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--release', type=Path, default=RELEASE)
    p.add_argument('--base', type=Path, help='Combined archive containing the verified household groups (defaults to the release archive)')
    p.add_argument('--facility-hdf', type=Path, help='Optional prebuilt fixed-clock facility shard')
    p.add_argument('--output', type=Path, required=True, help='New archive path')
    args = p.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.assemble-', dir=args.output.parent) as tmp:
        stage = Path(tmp)
        facilities = args.facility_hdf
        if facilities is None:
            facilities = stage/'facilities.h5'
            build_facilities(args.release/'facilities-fixed', facilities)
        result = stage/'combined.h5'
        assemble(args.base or args.release/'synthoria.h5', facilities, args.release, result)
        # Publish only to a new path, including when two processes request the same destination.
        args.output.hardlink_to(result)
    print(args.output, flush=True)


if __name__ == '__main__':
    main()
