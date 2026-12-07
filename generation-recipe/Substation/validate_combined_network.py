"""Check the combined DS22 network against the fixed-clock DS21 release and customer meters."""
import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

import h5py
import numpy as np
import pandas as pd
import tables

from package_minute_simulation import (
    HERE, N, NORMAL, START, VFIELDS, accumulate, blank_stats, energy_stats, ranges,
    read_csv, sha, utc, voltage_rows,
)

PREFIX = ['timestamp_utc', 'datetime_local']
OFFSET = 119
CHUNK = 16384
FIXED = timezone(timedelta(hours=-8))
# Station powers use kW/kvar in the CSV, and watts/vars in the archive.
# The CSV writer prints nine decimal places, and parsing introduces a few binary ulps.
CSV_ATOL = 5.3e-10


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


@dataclass(frozen=True)
class Channel:
    column: str
    path: str
    factor: int
    unit: str


def channel_map(archive, summary, services):
    mapping = summary['nilmtk']['building_map']
    expected_sites = ['SUB01', 'F1', 'F2', *[f'SYN-M{i:02}' for i in range(1, 57)],
                      'SYN-M-MILL01', 'SYN-M-GAS01', 'SYN-M-EV01']
    check([mapping[str(i)]['site'] for i in range(1, 63)] == expected_sites and
          len(mapping) == 62, 'Unexpected DS21 site/building inventory')
    power, voltage = [], []
    with tables.open_file(archive) as store:
        root = store.root._v_attrs.metadata
        control = summary['network_model']['control']
        check(root['station_voltage_control'] == control and control['setpoint_v_on_120_base'] == 122.25
              and control['half_band_v'] == .75, 'Wrong DS21 release/controller')
        for i, site in enumerate(expected_sites, start=1):
            b = OFFSET + i
            entry = mapping[str(i)]
            meta = store.get_node(f'/building{b}')._v_attrs.metadata
            descriptors = meta['elec_meters']
            check(meta['instance'] == b and meta['original_name'] == site, f'Wrong site identity at {b}')
            check({str(j) for j in descriptors} == set(entry['channels']), f'Meter inventory at {site}')
            service = services.get(site)
            if service:
                for field in ('customer_id', 'meter_id', 'feeder_id', 'transformer_id'):
                    check(meta[field] == service[field], f'{site} differs on {field}')
                check(meta['transformer_nameplate_kva'] == float(service['transformer_nameplate_kva'])
                      == entry['transformer_nameplate_kva'], f'{site} transformer nameplate')
                check(entry['transformer_id'] == service['transformer_id'], f'{site} transformer assignment')
            for j, item in sorted(descriptors.items()):
                channel = entry['channels'][str(j)]
                name, unit = channel['name'], channel['unit']
                location = f'/building{b}/elec/meter{j}'
                expected = {'physical_quantity': channel['quantity']}
                if channel['ac_type']:
                    expected['type'] = channel['ac_type']
                device = root['meter_devices'][item['device_model']]
                check(item['name'] == name and item['unit'] == unit and item['data_location'] == location
                      and expected in device['measurements'] and device['sample_period'] == 60,
                      f'Wrong channel metadata for {site}/{name}')
                column = f'{site}__{name}' if service else name
                (voltage if service else power).append(Channel(
                    column, location + '/table', 1000 if unit in ('W', 'var') else 1, unit))
    check(len(power) == 26 and len(voltage) == 236, 'Expected 262 network channels')
    return power, voltage


def evidence_files(store, release, summary):
    records = store['building120/release_records']
    expected = {name for name in summary['files'] if not name.startswith(('meter-voltages-', 'west-hydro-power-'))
                and name.endswith(('.csv', '.json'))} | {'simulation-summary.json'}
    check(set(records) == expected, 'Missing or extra embedded DS21 evidence files')
    checksums = {}
    for name in sorted(expected):
        ds = records[name]
        data = (release/name).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        check(ds.ndim == 1 and ds.dtype == np.dtype('uint8') and ds[:].tobytes() == data and
              ds.attrs['sha256'] == digest and ds.attrs['source_path'] == 'west-hydro/' + name,
              f'Embedded source file differs: {name}')
        if name != 'simulation-summary.json':
            check(summary['files'][name]['sha256'] == digest, f'Source manifest differs for {name}')
        checksums[name] = digest
    return checksums


def csv_blocks(store, release, stem, channels, year, first, end, checksums, summary, errors):
    path = release/f'{stem}-{year}.csv'
    checksums[path.name] = sha(path)
    check(checksums[path.name] == summary['files'][path.name]['sha256'], f'CSV hash differs: {path.name}')
    tables_by_col = [(c, store[c.path]) for c in channels]
    check(all(ds.shape == (N,) for _, ds in tables_by_col), f'{stem} HDF5 length differs')
    columns = [c.column for c in channels]
    pos = first
    with pd.read_csv(path, chunksize=CHUNK) as reader:
        for frame in reader:
            check(frame.columns[:2].tolist() == PREFIX and len(frame.columns) == len(columns)+2
                  and set(frame.columns[2:]) == set(columns), f'Wrong {stem} CSV columns')
            stop = pos + len(frame)
            check(stop <= end, f'{path.name} too long')
            seconds = START + np.arange(pos, stop, dtype=np.int64)*60
            stamps = seconds.astype('datetime64[s]')
            expected_utc = np.char.add(np.datetime_as_string(stamps, unit='s'), 'Z')
            local = np.datetime_as_string(stamps-np.timedelta64(8, 'h'), unit='s')
            expected_local = np.char.add(np.char.replace(local, 'T', ' '), '-08:00')
            check(np.array_equal(frame['timestamp_utc'], expected_utc) and
                  np.array_equal(frame['datetime_local'], expected_local), f'{path.name} clock at row {pos}')
            expected_axis = seconds*1_000_000_000
            values = np.empty((len(frame), len(channels)), dtype='float64', order='F')
            for j, (c, ds) in enumerate(tables_by_col):
                records = ds[pos:stop]
                check(np.array_equal(records['index'], expected_axis), f'{c.path} UTC at row {pos}')
                field_values = records['values_block_0'][:, 0] / c.factor
                error = np.max(np.abs(field_values - frame[c.column].to_numpy()))
                check(error <= CSV_ATOL, f'{path.name}:{c.column} at row {pos}, error {error}')
                errors[c.unit] = max(errors.get(c.unit, 0.), float(error*c.factor))
                values[:, j] = field_values
            yield pos, stop, values
            pos = stop
    check(pos == end, f'{path.name} incomplete')


def check_summary_row(observed, expected, label):
    for key, value in observed.items():
        if isinstance(value, str):
            check(value == str(expected[key]), f'{label}: {key}')
        elif isinstance(value, (int, np.integer)):
            check(value == int(expected[key]), f'{label}: {key}')
        else:
            # W -> kW and summation order account for machine precision differences.
            check(np.isclose(value, float(expected[key]), atol=1e-8, rtol=1e-12), f'{label}: {key}')


def customer_boundaries(store, powers, names):
    sites = {'f1': [3], 'f2': [1, 2, *range(8, 64)]}
    maxima = {}
    for feeder, buildings in sites.items():
        customer = np.zeros(N)
        for b in buildings:
            table = store[f'building{b}/elec/meter1/table']
            check(table.shape == (N,), f'Customer meter b{b} has wrong length')
            for a in range(0, N, 65536):
                records = table[a:a+65536]
                end = a + len(records)
                axis = (START + np.arange(a, end, dtype='int64')*60)*1_000_000_000
                check(np.array_equal(records['index'], axis), f'Customer meter b{b} UTC at {a}')
                customer[a:end] += records['values_block_0'][:, 0]/1000
        maxima[feeder] = float(np.abs(customer - powers[:, names.index(feeder + '_customer_kw')]).max())
        check(maxima[feeder] < 1e-8, f'{feeder}: customer boundary difference {maxima[feeder]} kW')
    return maxima


def audit_events(release, powers, names, control):
    history, change, commands, bus = (powers[:, names.index(k)] for k in
                                      ('tap_position', 'tap_change', 'tap_next_change', 'bus_120v_base'))
    target, band = control['setpoint_v_on_120_base'], control['half_band_v']
    expected = np.where((bus < target-band) & (history < control['maximum_tap']), 1,
                        np.where((bus > target+band) & (history > control['minimum_tap']), -1, 0))
    check(history[0] == control['initial_tap'] and np.array_equal(expected, commands)
          and np.array_equal(np.diff(history), commands[:-1]), 'Delayed tap control')
    moves = np.flatnonzero(change)
    ledger = read_csv(release/'tap-events.csv')
    check(len(moves) == len(ledger), 'Tap event count')
    for minute, row in zip(moves, ledger):
        t = datetime.fromtimestamp(START+60*int(minute), timezone.utc)
        check(utc(minute) == row['timestamp_utc'] and
              t.astimezone(FIXED).isoformat(sep=' ') == row['datetime_local'] and
              history[minute-1] == int(row['previous_tap']) and history[minute] == int(row['new_tap']) and
              change[minute] == int(row['step_direction']) and bus[minute-1] == float(row['previous_bus_120base_v'])
              and bus[minute] == float(row['new_bus_120base_v']), f'Tap event differs at minute {minute}')
    return len(moves)


def validate(archive, release):
    archive, release = Path(archive), Path(release)
    summary = json.loads((release/'simulation-summary.json').read_text())
    services = {s['meter_id']: s for feeder in ('F1', 'F2')
                for s in read_csv(HERE/f'{feeder} service connections.csv')}
    power, voltage = channel_map(archive, summary, services)
    names = [c.column for c in power]
    ordered_services = [services[c.column.split('__')[0]] for c in voltage[::4]]
    limits = np.array([NORMAL[int(s['secondary_voltage_ll_v'])] for s in ordered_services])
    by_period = {(r['period'], r['meter_id']): r for r in read_csv(release/'meter-voltage-checks.csv')}
    check(len(by_period) == 4*59, 'Voltage summary coverage')
    energy = {r['period']: r for r in read_csv(release/'energy-and-taps.csv')}
    check(set(energy) == {'2015', '2016', '2017', '2015-2017'}, 'Energy periods')
    powers = np.empty((N, 26), dtype='float64')
    whole = blank_stats(59)
    errors = {}
    with h5py.File(archive) as store:
        checksums = evidence_files(store, release, summary)
        for year, start, end in ranges():
            for a, b, values in csv_blocks(store, release, 'west-hydro-power', power, year, start, end,
                                           checksums, summary, errors):
                powers[a:b] = values
            yearly = blank_stats(59)
            for a, b, values in csv_blocks(store, release, 'meter-voltages', voltage, year, start, end,
                                           checksums, summary, errors):
                v = values.reshape(b-a, 59, 4)
                flags = np.empty(v.shape, dtype=bool)
                flags[:, :, ::2] = v[:, :, ::2] < limits[:, ::2]
                flags[:, :, 1::2] = v[:, :, 1::2] > limits[:, 1::2]
                outside = flags.any(axis=2)
                for stats in (yearly, whole):
                    accumulate(stats, v, a, flags, outside)
            for row in voltage_rows(ordered_services, yearly, limits, end-start, str(year)):
                check_summary_row(row, by_period[str(year), row['meter_id']], f'{year}:{row["meter_id"]}')
            check_summary_row(energy_stats(powers[start:end], names, start), energy[str(year)], str(year))
            print(f'Checked all {year} network columns, clocks and annual summaries.', flush=True)
        for row in voltage_rows(ordered_services, whole, limits, N, '2015-2017'):
            check_summary_row(row, by_period['2015-2017', row['meter_id']], row['meter_id'])
        check_summary_row(energy_stats(powers, names, 0), energy['2015-2017'], '2015-2017')
        boundaries = customer_boundaries(store, powers, names)
    count = int(whole['counts'][:, 4].sum())
    check(count == summary['voltage_checks']['outside_normal_meter_minutes'] == 0 and
          read_csv(release/'meter-voltage-exceptions.csv') == [], 'Voltage exceptions differ from final release')
    taps = audit_events(release, powers, names, summary['network_model']['control'])
    assets = read_csv(release/'asset-loading-checks.csv')
    over = [r['asset_id'] for r in assets if int(r['minutes_above_nameplate'])]
    check(len(assets) == len({r['asset_id'] for r in assets}) == 262 and
          over == summary['assets_exceeding_continuous_rating'] == [], 'Equipment overload summary')
    return dict(
        method='Read every combined station, feeder and delivered-voltage sample against the six canonical '
               'annual CSVs and both CSV clocks. Recomputed annual and three-year voltage and energy summaries, '
               'tap commands, the event ledger and the two feeder customer boundaries. Matched the embedded '
               'DS21 evidence to its source bytes, including the asset-loading register.',
        minutes_per_series=N, network_buildings=62, power_bus_and_tap_series=len(power),
        delivered_voltage_series=len(voltage), series=len(power)+len(voltage),
        sample_values_checked=N*(len(power)+len(voltage)), csv_absolute_tolerance_in_source_units=CSV_ATOL,
        max_absolute_csv_difference_by_hdf_unit=errors, meter_minutes=59*N, outside_normal_meter_minutes=count,
        equipment_register_rows_verified=len(assets), assets_above_nameplate=over, tap_events_verified=taps,
        tap_transitions_verified=N-1, h01_line_to_neutral_v=whole['extrema'][0, :2].tolist(),
        maximum_customer_boundary_disagreement_kw=boundaries, station_source_kwh=float(energy['2015-2017']['station_source_kwh']),
        network_losses_kwh=float(energy['2015-2017']['network_loss_kwh']), source_sha256=checksums)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--release', type=Path, default=HERE.parent/'final_dataset/west-hydro')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = validate(args.archive, args.release)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False)+'\n')
    print(f"Verified {report['sample_values_checked']:,} network values", flush=True)
