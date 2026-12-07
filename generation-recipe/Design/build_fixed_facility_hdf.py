"""Package the fixed UTC−08:00 facility CSVs as NILMTK buildings 1–7 for DS22."""
import argparse
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd


DEFAULT_SOURCE = Path(__file__).resolve().parents[1] / 'final_dataset' / 'facilities-fixed'
START = pd.Timestamp('2015-01-01T08:00:00Z')
END = pd.Timestamp('2018-01-01T08:00:00Z')
MILL = ('total_kw', 'saw_line_kw', 'planer_kw', 'extraction_conveyors_kw',
        'evening_secondary_kw', 'kilns_kw', 'maintenance_kw', 'site_services_kw', 'river_pump_kw')
EV = ('lot_kw', 'port_1_kw', 'port_2_kw', 'port_3_kw', 'port_4_kw')
FACILITY_GROUPS = (
    # instance, original NILMTK name, fixed-clock CSV stem, interval (s), columns in meter order
    (1, 'grasshoppers-minute', 'grasshoppers-minute', 60,
     ('station_kw', 'refrigeration_kw', 'opening_increment_kw')),
    (2, 'public-ev-minute', 'public-ev-minute', 60, EV + ('external_worker_kw',)),
    (3, 'faux-mill-minute-2015-2017', 'faux-mill-minute', 60, MILL),
    (4, 'faux-mill-quarter-hour-2015-2017', 'faux-mill-quarter-hour', 900, MILL),
    (5, 'grasshoppers-quarter-hour-energy', 'grasshoppers-quarter-hour-energy', 900, ('station_kwh',)),
    (6, 'public-ev-quarter-hour-energy', 'public-ev-quarter-hour-energy', 900,
     tuple(name.replace('_kw', '_kwh') for name in EV)),
    (7, 'faux-mill-quarter-hour-energy', 'faux-mill-quarter-hour-energy', 900,
     tuple(name.replace('_kw', '_kwh') for name in MILL)),
)
OPERATION_UNITS = {
    2: {'occupied_stalls': 'stalls', 'active_ports': 'ports', 'external_worker_stalls': 'stalls'},
    3: {'mill_river_l': 'L per interval', 'mill_meter_m3': 'cumulative m³',
        'primary_shift': 'flag', 'evening_shift': 'flag', 'staffed_workday': 'flag'}
}


def write_facility(store, source, building, original, csv_stem, seconds, names):
    filename = csv_stem + '.csv'
    energy = names[0].endswith('_kwh')
    quantity, model, unit = (('energy', 'energy_900s', 'kWh') if energy else
                             ('power', f'synthetic_{seconds}s', 'W'))
    keys = {name: f'/building{building}/elec/meter{i}' for i, name in enumerate(names, 1)}
    columns = pd.MultiIndex.from_tuples([(quantity, 'active')], names=['physical_quantity', 'type'])
    operations = OPERATION_UNITS.get(building, {})
    records = f'/building{building}/facility_records/operations'
    step = pd.Timedelta(seconds, unit='s')
    n = 0
    for block in pd.read_csv(source / filename, chunksize=65_536, float_precision='round_trip'):
        expected_columns = {'timestamp_utc', 'datetime_local', *names, *operations}
        if set(block) != expected_columns:
            raise ValueError(f'{filename}: source schema changed: {set(block) ^ expected_columns}')
        index = pd.date_range(START + n * step, periods=len(block), freq=step, name='timestamp_utc')
        if (not block['timestamp_utc'].str.endswith('Z').all()
                or not block['datetime_local'].str.endswith('-08:00').all()
                or any(not pd.DatetimeIndex(pd.to_datetime(block[col], utc=True)).equals(index)
                       for col in ('timestamp_utc', 'datetime_local'))):
            raise ValueError(f'{filename}: incorrect fixed-clock timestamp in block starting at {n}')
        if not np.isfinite(block[[*names, *operations]].to_numpy()).all():
            raise ValueError(f'{filename}: non-finite reading in block starting at {n}')
        for name in names:
            values = block[name].to_numpy(dtype=np.float64)
            if not energy:
                values = values * 1000.0
            store.append(keys[name], pd.DataFrame(values, index=index, columns=columns), index=False)
        if operations:
            context = block[list(operations)].copy()
            context.index = index
            store.append(records, context, index=False)
        n += len(block)
    if START + n * step != END:
        raise ValueError(f'{filename}: {n} rows at {seconds} s do not span the full release')
    meters = {}
    for i, name in enumerate(names, 1):
        meter = dict(device_model=model, data_location=keys[name], name=name, unit=unit,
                     source_column=name)
        if i == 1:
            meter['site_meter'] = True
        else:
            meter['submeter_of'] = 1
        if name == 'external_worker_kw':
            meter['aggregation_role'] = 'Overlapping cohort included in port and lot totals.'
        meters[i] = meter
    source_file = 'facilities-fixed/' + filename
    store.get_node(f'/building{building}')._v_attrs.metadata = dict(
        instance=building, original_name=original, source_file=source_file,
        elec_meters=meters, appliances=[])
    if operations:
        store.get_storer(records).attrs.source_file = source_file
        store.get_storer(records).attrs.units = operations
    return model, dict(model=model, sample_period=seconds, max_sample_period=seconds,
                       measurements=[{'physical_quantity': quantity, 'type': 'active'}])


def build_facilities(source, output):
    """Build a new seven-group shard for import into the combined archive."""
    source, output = Path(source), Path(output)
    if output.exists():
        raise FileExistsError(f'Choose a new output file: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix='.ds22-facilities-') as scratch:
        work = Path(scratch) / 'facilities.h5'
        with pd.HDFStore(work, 'w', complevel=3, complib='zlib') as store:
            devices = {}
            for args in FACILITY_GROUPS:
                model, description = write_facility(store, source, *args)
                devices[model] = description
            sessions = pd.read_csv(source / 'public-ev-sessions.csv', float_precision='round_trip')
            session_key = '/building2/facility_records/sessions'
            store.put(session_key, sessions, format='table', index=False)
            store.get_storer(session_key).attrs.source_file = 'facilities-fixed/public-ev-sessions.csv'
            store.root._v_attrs.metadata = dict(name='SynthoriaFixedFacilities2015_2017',
                                                timezone='Etc/GMT+8', datetime_local_offset='-08:00',
                                                interval_start_timezone='UTC', meter_devices=devices)
        # Publish only a closed, complete file and preserve any concurrent output.
        os.link(work, output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=DEFAULT_SOURCE, help='Directory of fixed-clock facility CSVs')
    parser.add_argument('--output', type=Path, required=True, help='New facility HDF5 shard')
    args = parser.parse_args()
    build_facilities(args.source, args.output)
