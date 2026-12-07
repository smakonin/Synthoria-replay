"""Read fixed-clock facility data back from a combined release and check the source CSVs."""
import argparse
import hashlib
import json
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from nilmtk import DataSet


START = pd.Timestamp('2015-01-01T08:00:00Z')
STOP = pd.Timestamp('2018-01-01T08:00:00Z')
MILL = ['total_kw', 'saw_line_kw', 'planer_kw', 'extraction_conveyors_kw',
        'evening_secondary_kw', 'kilns_kw', 'maintenance_kw', 'site_services_kw', 'river_pump_kw']
STORE = ['station_kw', 'refrigeration_kw', 'opening_increment_kw']
EV = ['lot_kw', 'port_1_kw', 'port_2_kw', 'port_3_kw', 'port_4_kw', 'external_worker_kw']
SITES = {1: ('grasshoppers', STORE, STORE[:1]), 2: ('public-ev', EV, EV[:5]), 3: ('faux-mill', MILL, MILL)}
CONTEXT = {
    2: ['occupied_stalls', 'active_ports', 'external_worker_stalls'],
    3: ['mill_river_l', 'mill_meter_m3', 'primary_shift', 'evening_shift', 'staffed_workday'],
}
BLOCK = 60_000


def require(condition, message):
    if not condition:
        raise ValueError(message)


def compare(actual, expected, tolerance, label):
    require(actual.shape == expected.shape, f'{label}: array shapes differ')
    error = float(np.max(np.abs(actual - expected), initial=0))
    require(np.isfinite(error) and error <= tolerance, f'{label}: maximum error {error} exceeds {tolerance}')
    return error


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check_axis(actual, expected, label):
    require(isinstance(actual, pd.DatetimeIndex) and actual.tz is not None and
            actual.tz_convert('UTC').equals(expected), f'{label}: timestamp mismatch')


def read_series_csv(path, fields, step):
    axis = pd.date_range(START, STOP, freq=f'{step}min', inclusive='left')
    values = np.empty((len(axis), len(fields)), dtype='float64')
    pos = 0
    for chunk in pd.read_csv(path, float_precision='round_trip', chunksize=BLOCK):
        end = pos + len(chunk)
        require(list(chunk)[:2] == ['timestamp_utc', 'datetime_local'] and
                set(chunk.columns[2:]) == set(fields),
                f'{path.name}: unexpected CSV columns')
        window = axis[pos:end]
        check_axis(pd.DatetimeIndex(pd.to_datetime(chunk['timestamp_utc'], utc=True, format='%Y-%m-%dT%H:%M:%SZ')),
                   window, path.name)
        require(chunk['datetime_local'].str.endswith('-08:00').all(), f'{path.name}: fixed local offset mismatch')
        check_axis(pd.DatetimeIndex(pd.to_datetime(chunk['datetime_local'], utc=True,
                                                   format='%Y-%m-%d %H:%M:%S%z')), window, path.name)
        values[pos:end] = chunk[fields].to_numpy()
        pos = end
    require(pos == len(axis) and np.isfinite(values).all(), f'{path.name}: incomplete or nonfinite CSV')
    return axis, values


def read_meters(dataset, building, columns, source, axis, expected, step, quantity):
    group = dataset.buildings[building]
    require(group.metadata['instance'] == building and
            Path(group.metadata['source_file']).name == source.name, f'{building}: incorrect building provenance')
    require(sorted(m.instance() for m in group.elec.meters) == list(range(1, len(columns) + 1)),
            f'{building}: incomplete meter inventory')
    scale, unit = (1000, 'W') if quantity == 'power' else (1, 'kWh')
    maximum = 0.
    for number, name in enumerate(columns, 1):
        meter = group.elec[number]
        meta = meter.metadata
        label = f'{source.name} /building{building}/elec/meter{number}'
        require(meta['name'] == meta['source_column'] == name and meta['unit'] == unit and
                meta['data_location'] == f'/building{building}/elec/meter{number}' and
                meter.device['sample_period'] == step * 60 and
                {'physical_quantity': quantity, 'type': 'active'} in meter.device['measurements'],
                f'{label}: name, units, locator or measurement metadata mismatch')
        require(meta.get('site_meter', False) if number == 1 else meta.get('submeter_of') == 1,
                f'{label}: incorrect site meter or parent meter')
        if name == 'external_worker_kw':
            require('overlapping' in meta['aggregation_role'].lower(), f'{label}: worker cohort overlap is unspecified')
        pos = 0
        for table in meter.load(physical_quantity=quantity, ac_type='active', chunksize=len(axis) + 1):
            end = pos + len(table)
            check_axis(table.index, axis[pos:end], label)
            require(table.columns.tolist() == [(quantity, 'active')], f'{label}: wrong signal')
            maximum = max(maximum, compare(table.iloc[:, 0].to_numpy(), expected[pos:end, number-1] * scale,
                                           1e-7 if unit == 'W' else 1e-12, label))
            pos = end
        require(pos == len(axis), f'{label}: incomplete HDF series')
    return dict(source=source.name, source_sha256=sha(source), quantity=quantity, unit=unit,
                interval_seconds=step*60, rows=len(axis), meter_columns=columns,
                sample_values=len(columns)*len(axis), maximum_csv_error=maximum)


def check_context(store, building, axis, columns, expected):
    path = f'/building{building}/facility_records/operations'
    pos = 0
    for chunk in store.select(path, chunksize=BLOCK):
        end = pos + len(chunk)
        check_axis(chunk.index, axis[pos:end], path)
        require(list(chunk) == columns, f'{path}: incorrect context columns')
        compare(chunk.to_numpy(), expected[pos:end], 0, path)
        pos = end
    require(pos == len(axis), f'{path}: incomplete records')
    return dict(path=path, rows=pos, columns=columns, values_checked=pos*len(columns), maximum_error=0)


def check_sessions(store, path):
    csv = pd.read_csv(path, float_precision='round_trip')
    records = store['/building2/facility_records/sessions']
    require(csv.index.equals(records.index) and list(records) == list(csv), 'EV session table shape or columns differ')
    pd.testing.assert_frame_equal(csv, records, check_dtype=False, check_exact=True)
    return dict(source=path.name, source_sha256=sha(path), records=len(records), columns=list(records),
                values_checked=records.size, comparison='All strings, numeric fields, missing values and row order')


def validate(hdf, release):
    directory = release / 'facilities-fixed'
    ds21 = json.loads((release/'west-hydro/input-provenance.json').read_text())['facilities']
    source_hashes = {Path(row['file']).name: row['sha256'] for row in ds21.values()}
    sites = {}
    operations = []
    rebinned = {}
    # Independent fingerprints published with the original facility releases.
    mill = json.loads((directory/'faux-mill-fixed-validation.json').read_text())
    ev_store = json.loads((directory/'grasshoppers-public-ev-validation.json').read_text())
    energy_report = json.loads((directory/'grasshoppers-public-ev-quarter-hour-validation.json').read_text())
    lineage = {**mill['file_sha256'], **ev_store['outputs']}
    for site in ('grasshoppers', 'public-ev'):
        lineage[energy_report[site]['file']] = energy_report[site]['sha256']
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', message="Building .* has an empty 'appliances' list.")
        dataset = DataSet(str(hdf))
    try:
        require(dataset.metadata['timezone'] == 'Etc/GMT+8', 'Combined NILMTK local timezone mismatch')
        with pd.HDFStore(hdf, 'r') as store:
            for b, (site, channels, integrated_channels) in SITES.items():
                aux = CONTEXT.get(b, [])
                minute = directory / f'{site}-minute.csv'
                axis, samples = read_series_csv(minute, channels + aux, 1)
                sites[b] = read_meters(dataset, b, channels, minute, axis, samples, 1, 'power')
                require(sites[b]['source_sha256'] == source_hashes[minute.name],
                        f'{minute}: DS21 input fingerprint mismatch')
                if aux:
                    operations.append(check_context(store, b, axis, aux, samples[:, len(channels):]))
                # Only electrical columns with released kWh/mean records enter this integration.
                expected_kw = samples[:, :len(integrated_channels)].reshape(-1,15,len(integrated_channels)).mean(axis=1)
                energy = directory / f'{site}-quarter-hour-energy.csv'
                names = [s.removesuffix('_kw') + '_kwh' for s in integrated_channels]
                qaxis, kwh = read_series_csv(energy, names, 15)
                sites[b+4] = read_meters(dataset, b+4, names, energy, qaxis, kwh, 15, 'energy')
                err = compare(kwh, expected_kw / 4, 1e-9, energy.name)
                rebinned[site] = dict(quarter_hours=len(qaxis), energy_channels=len(names),
                                      maximum_difference_kwh=err, energy_values_checked=kwh.size)
                if b == 3:
                    mean = directory/'faux-mill-quarter-hour.csv'
                    qaxis, kw = read_series_csv(mean, MILL, 15)
                    sites[4] = read_meters(dataset, 4, MILL, mean, qaxis, kw, 15, 'power')
                    rebinned[site]['mean_kw_values_checked'] = kw.size
                    rebinned[site]['maximum_mean_difference_kw'] = compare(kw, expected_kw, 2e-9, mean.name)
                    rebinned[site]['maximum_mean_times_interval_difference_kwh'] = compare(kw / 4, kwh, 1e-9, mean.name)
            ledger = check_sessions(store, directory/'public-ev-sessions.csv')
            for report in [*sites.values(), ledger]:
                require(report['source_sha256'] == lineage[report['source']],
                        f"Source fingerprint differs from facility release: {report['source']}")
    finally:
        dataset.store.close()
    return dict(timezone='Etc/GMT+8', interval_start_utc=str(START), exclusive_end_utc=str(STOP),
                energy_interval_definition='Sum of 15 one-minute mean kW samples divided by 60.',
                power_csv_tolerance_w=1e-7, energy_csv_tolerance_kwh=1e-12,
                sites={str(b): sites[b] for b in sorted(sites)},
                electrical_series=sum(len(v['meter_columns']) for v in sites.values()),
                electrical_values_checked=sum(v['sample_values'] for v in sites.values()),
                ancillary_minute_tables=operations, ancillary_minute_values_checked=sum(v['values_checked'] for v in operations),
                quarter_hour_reconciliation=rebinned, session_ledger=ledger)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hdf', type=Path, required=True)
    parser.add_argument('--release-dir', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = validate(args.hdf, args.release_dir)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + '\n')
    print(f"Checked {result['electrical_values_checked']:,} electrical samples across {result['electrical_series']} facility channels.")
