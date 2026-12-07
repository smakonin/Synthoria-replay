"""Reconcile every residential meter in the combined DS22 HDF5 with the released CSVs."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
import hashlib
import json
from pathlib import Path

import h5py
import numpy as np
import pandas as pd


DEFAULT_SOURCE = Path(__file__).resolve().parents[1] / 'final_dataset' / 'household-electricity'
MINUTES = 1_578_240
QUARTERS = MINUTES // 15
BLOCK_QUARTERS = 4096
CLOCK_COLUMNS = ['timestamp_utc', 'datetime_local']


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def sha256(path):
    with path.open('rb') as data:
        return hashlib.file_digest(data, 'sha256').hexdigest()


def csv_rows(path):
    with path.open(newline='') as data:
        return list(csv.DictReader(data))


def init_worker():
    # Reuse the complete clock across files; exact string matching also verifies the local offset.
    global UTC_TEXT, LOCAL_TEXT, UTC_NS
    axis = np.datetime64('2015-01-01T08:00:00', 's') + np.arange(MINUTES) * np.timedelta64(1, 'm')
    UTC_TEXT = np.char.add(np.datetime_as_string(axis, unit='s'), 'Z').astype(object)
    local = np.datetime_as_string(axis - np.timedelta64(8, 'h'), unit='s')
    LOCAL_TEXT = np.char.add(np.char.replace(local, 'T', ' '), '-08:00').astype(object)
    UTC_NS = axis.astype('datetime64[ns]').astype(np.int64)


def meter_tables(archive, store, old_store, building, hid, quantity, columns, rows):
    group = f'/building{building}'
    meta = store.get_node(group)._v_attrs.metadata
    require(meta['instance'] == building and meta['original_name'] == hid + '-' + quantity,
            f'{hid}: {group} metadata identity')
    if old_store is not None:
        require(meta == old_store.get_node(group)._v_attrs.metadata, f'{hid}: changed {group} metadata')
    require(sorted(meta['elec_meters']) == list(range(1, len(columns) + 1)), f'{group}: meter instances')
    tables = []
    for j, col in enumerate(columns, 1):
        key = f'{group}/elec/meter{j}'
        meter = meta['elec_meters'][j]
        device = 'synthetic_60s' if quantity == 'power' else 'energy_900s'
        require(meter.get('name') == col and meter.get('data_location') == key and
                meter.get('device_model') == device and
                (meter.get('site_meter') is True if j == 1 else meter.get('submeter_of') == 1),
                f'{key}: meter metadata')
        storer = store.get_storer(key)
        require(storer.non_index_axes == [(1, [(quantity, 'active')])] and
                str(storer.info['index']['tz']) == 'UTC', f'{key}: measurement labels or index timezone')
        table = archive[key + '/table']
        require(table.shape == (rows,) and table.dtype.names == ('index', 'values_block_0') and
                table.dtype['values_block_0'].shape == (1,), f'{key}: meter table layout')
        tables.append(table)
    return tables


def compare_series(block, tables, columns, position, stride, tolerance, filename):
    end = position + len(block)
    index = slice(position * stride, end * stride, stride)
    require(list(block) == CLOCK_COLUMNS + columns and end * stride <= MINUTES,
            f'{filename}: extra rows or column mismatch at {position}')
    require(np.array_equal(block.timestamp_utc, UTC_TEXT[index]) and
            np.array_equal(block.datetime_local, LOCAL_TEXT[index]), f'{filename}: interval labels at {position}')
    values = block[columns].to_numpy(dtype=np.float64)
    require(np.isfinite(values).all(), f'{filename}: non-finite sample at {position}')
    max_error = 0.
    # A hard-linked zero series can have several logical meter names. Check every CSV
    # column, while decompressing the shared table only once per block.
    readings = {}
    for j, table in enumerate(tables):
        if table.id not in readings:
            data = table[position:end]
            require(np.array_equal(data['index'], UTC_NS[index]), f'{table.name}: HDF5 time at {position}')
            readings[table.id] = data['values_block_0'][:, 0]
        error = float(np.max(np.abs(readings[table.id] - values[:, j])))
        require(error <= tolerance, f'{filename}: meter {j+1} differs by {error} at block {position}')
        max_error = max(max_error, error)
    return values, max_error


def check_home(inputs):
    i, archive_path, source, previous, channel_rows, inventory = inputs
    hid = f'SYN-H{i:02d}'
    power_columns = [r['power_column'] for r in channel_rows]
    energy_columns = [r['energy_column'] for r in channel_rows]
    names = [hid + suffix for suffix in ('-minute-power.csv', '-quarter-hour-energy.csv')]
    files = [source / name for name in names]
    hashes = {}
    for f, building, rows in zip(files, (7+i, 63+i), (MINUTES, QUARTERS)):
        entry = inventory[f.name]
        require(entry['home'] == hid and int(entry['building']) == building and
                int(entry['rows']) == rows and int(entry['electrical_channels']) == 27,
                f'{f.name}: inventory mapping')
        hashes[f.name] = sha256(f)
        require(hashes[f.name] == entry['sha256'], f'{f.name}: CSV checksum')
    errors = np.zeros(3)
    pos = 0
    old = pd.HDFStore(previous, mode='r') if previous else None
    try:
        with (pd.HDFStore(archive_path, mode='r') as store, h5py.File(archive_path, 'r') as archive,
              pd.read_csv(files[0], chunksize=BLOCK_QUARTERS * 15, float_precision='round_trip') as powers,
              pd.read_csv(files[1], chunksize=BLOCK_QUARTERS, float_precision='round_trip') as energies):
            power = meter_tables(archive, store, old, i+7, hid, 'power', power_columns, MINUTES)
            energy = meter_tables(archive, store, old, i+63, hid, 'energy', energy_columns, QUARTERS)
            for p, e in zip(powers, energies, strict=True):
                require(len(p) == 15 * len(e), f'{hid}: incomplete quarter-hour block')
                v, pe = compare_series(p, power, power_columns, pos * 15, 1, 1e-10, names[0])
                q, ee = compare_series(e, energy, energy_columns, pos, 15, 1e-12, names[1])
                integrated = v.reshape(len(e), 15, len(power_columns)).sum(axis=1) / 60_000
                ie = float(np.max(np.abs(integrated - q)))
                require(ie <= 1e-12, f'{hid}: quarter-hour reintegration error {ie} at block {pos}')
                errors = np.maximum(errors, (pe, ee, ie))
                pos += len(e)
    finally:
        if old is not None:
            old.close()
    require(pos == QUARTERS, f'{hid}: missing rows')
    return dict(home=hid, minute_building=i+7, energy_building=i+63, source_sha256=hashes,
                maximum_power_csv_error_W=errors[0], maximum_energy_csv_error_kWh=errors[1],
                maximum_quarter_hour_integration_error_kWh=errors[2])


def validate(archive, source, previous, workers):
    channels = csv_rows(source/'channel-inventory.csv')
    require([int(r['meter']) for r in channels] == list(range(1, 28)), 'Incorrect channel inventory')
    file_inventory = csv_rows(source/'file-inventory.csv')
    inventory = {r['file']: r for r in file_inventory}
    require(len(inventory) == len(file_inventory) == 112, 'Need 112 unique household source files')
    tasks = [(i, archive, source, previous, channels, inventory) for i in range(1, 57)]
    results = []
    with ProcessPoolExecutor(max_workers=workers, initializer=init_worker) as pool:
        for home in pool.map(check_home, tasks):
            results.append(home)
            print(f"{home['home']} checked", flush=True)
    return dict(homes=56, buildings=112, logical_meter_series=56*27*2,
                sample_values_checked=56*27*(MINUTES + QUARTERS),
                power_samples_checked=56*27*MINUTES, energy_samples_checked=56*27*QUARTERS,
                quarter_hour_integrals_checked=56*27*QUARTERS, minutes_per_home=MINUTES,
                quarter_hours_per_home=QUARTERS, fixed_local_offset='-08:00', input_files_checked=112,
                first_utc='2015-01-01T08:00:00Z', exclusive_end_utc='2018-01-01T08:00:00Z',
                file_inventory_sha256=sha256(source/'file-inventory.csv'),
                channel_inventory_sha256=sha256(source/'channel-inventory.csv'),
                previous_building_metadata_compared=previous is not None,
                maximum_power_csv_error_W=max(h['maximum_power_csv_error_W'] for h in results),
                maximum_energy_csv_error_kWh=max(h['maximum_energy_csv_error_kWh'] for h in results),
                maximum_quarter_hour_integration_error_kWh=max(h['maximum_quarter_hour_integration_error_kWh'] for h in results),
                method='All 27 channels in each home at both resolutions, checked against published CSVs and their inventory hashes. Compared HDF5 UTC axis and both formatted CSV clock fields at every interval. Integrated minute W over non-overlapping 15-minute blocks to obtain kWh.', per_home=results)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--source', type=Path, default=DEFAULT_SOURCE)
    parser.add_argument('--previous', type=Path, help='Previous archive for building metadata comparisons')
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = validate(args.archive, args.source, args.previous, args.workers)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
