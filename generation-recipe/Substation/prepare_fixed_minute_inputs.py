"""Prepare DS21's fixed-standard-time site powers from the released minute meters."""
import argparse
import csv
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
HOUSES = ROOT / 'final_dataset' / 'household-electricity'
FACILITIES = ROOT / 'final_dataset' / 'facilities-fixed'
PORTS = [f'port_{i}_kw' for i in range(1, 5)]
SITES = {'mill': ('SYN-MILL01', 'faux-mill-minute.csv', 'total_kw'),
         'grasshoppers': ('SYN-GAS01', 'grasshoppers-minute.csv', 'station_kw'),
         'public_ev': ('SYN-EV01', 'public-ev-minute.csv', 'lot_kw')}
HOMES = [f'SYN-H{i:02d}' for i in range(1, 57)]
N = 1578240
YEAR_BOUNDS = {'2015': (0, 525600), '2016': (525600, 1052640), '2017': (1052640, N)}
CLOCK_COLUMNS = ['timestamp_utc', 'datetime_local']
SCENARIO = 'fixed-utc-08-released-homes'
CHUNK = 100000


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def csv_records(path):
    with path.open(newline='', encoding='utf-8-sig') as stream:
        return list(csv.DictReader(stream))


def clock_labels():
    first = date(2015,1,1)
    times = [f'{h:02d}:{m:02d}:00' for h in range(24) for m in range(60)]
    dates = [(first + timedelta(days=i)).isoformat() for i in range(N//1440 + 1)]
    utc = [day+'T'+time+'Z' for day in dates for time in times]
    local = [day+' '+time+'-08:00' for day in dates[:-1] for time in times]
    # At local midnight the UTC day is already eight elapsed hours old.
    return np.asarray(utc[480:480+N], dtype=object), np.asarray(local, dtype=object)


def read_series(path, fields, clock, interval=1):
    expected_rows = N // interval
    data = np.empty((len(fields), expected_rows), dtype='float64')
    pos = 0
    with path.open('rb') as stream:
        header = stream.readline().decode('utf-8-sig').rstrip().split(',')
        if header[:2] != CLOCK_COLUMNS:
            raise ValueError(f'{path.name}: UTC and fixed local fields must be first')
        stream.seek(0)
        for block in pd.read_csv(stream, usecols=CLOCK_COLUMNS + fields, chunksize=CHUNK,
                                 float_precision='round_trip', keep_default_na=False):
            end = pos + len(block)
            if end > expected_rows:
                raise ValueError(f'{path.name}: extra intervals')
            for key, expected in zip(CLOCK_COLUMNS, clock):
                if not np.array_equal(block[key].to_numpy(), expected[pos*interval:end*interval:interval]):
                    raise ValueError(f'{path.name}: incorrect {key} at rows {pos}–{end}')
            data[:,pos:end] = block[fields].to_numpy(dtype='float64').T
            pos = end
    if pos != expected_rows or not np.isfinite(data).all():
        raise ValueError(f'{path.name}: incomplete or nonfinite power series')
    return data


def stage_homes(directory, clock):
    inventory_file = HOUSES / 'file-inventory.csv'
    inventory = {r['file']:r for r in csv_records(inventory_file)}
    published = {r['home']:r for r in csv_records(HOUSES/'whole-home-validation.csv')}
    if set(published) != set(HOMES):
        raise ValueError('Incomplete residential validation register')
    generation = np.memmap(directory/'signed-homes.bin', dtype='<f8', mode='w+', shape=(len(HOMES),N))

    def load_one(item):
        i, home = item
        power = HOUSES/f'{home}-minute-power.csv'
        energy = HOUSES/f'{home}-quarter-hour-energy.csv'
        for path, expected_rows in ((power, N), (energy, N//15)):
            entry = inventory[path.name]
            if (entry['home'] != home or int(entry['rows']) != expected_rows
                    or sha(path) != entry['sha256']):
                raise ValueError(f'{home}: {path.name} differs from published file inventory')
        net_w, inj_w, exp_w = read_series(power, ['net_meter_W', 'grid_import_W', 'grid_export_W'], clock)
        if np.min(inj_w) < 0 or np.min(exp_w) < 0 or np.any((inj_w > 0) & (exp_w > 0)):
            raise ValueError(f'{home}: invalid directional registers')
        discrepancy = float(np.max(np.abs(net_w - (inj_w - exp_w))))
        if discrepancy > 2e-6:
            raise ValueError(f'{home}: inconsistent signed utility register')
        quarters = read_series(energy, ['net_meter_kWh'], clock, interval=15)[0]
        q_error = float(np.max(abs(quarters - net_w.reshape(-1,15).sum(axis=1)/60000)))
        if q_error > 2e-9:
            raise ValueError(f'{home}: quarter-hour energy mismatch of {q_error} kWh')
        import_kwh = float(inj_w.sum() / 60000)
        export_kwh = float(exp_w.sum() / 60000)
        if (abs(import_kwh - float(published[home]['import_kWh'])) > 1e-4 or
                abs(export_kwh - float(published[home]['export_kWh'])) > 1e-4):
            raise ValueError(f'{home}: three-year directional energy differs from release validation')
        generation[i] = net_w/1000
        return dict(home_id=home, meter_id=f"SYN-M{home[-2:]}", power_file=power.name,
                    power_sha256=inventory[power.name]['sha256'], quarter_hour_file=energy.name,
                    quarter_hour_sha256=inventory[energy.name]['sha256'], import_kwh=import_kwh,
                    export_kwh=export_kwh, export_minutes=int(np.count_nonzero(net_w < 0)),
                    minimum_net_kw=float(net_w.min()/1000), maximum_net_kw=float(net_w.max()/1000),
                    maximum_directional_error_w=discrepancy, maximum_quarter_hour_error_kwh=q_error)

    with ThreadPoolExecutor(max_workers=4) as pool:
        records = list(pool.map(load_one, enumerate(HOMES)))
    generation.flush()
    del generation
    register = dict(scenario_id=SCENARIO, file='signed-homes.bin', dtype='<f8', shape=[len(HOMES),N],
                    conversion='net_meter_W / 1000. Positive imports and negative exports are retained.',
                    published_home_directory=str(HOUSES.relative_to(ROOT)), ordered_home_ids=HOMES,
                    whole_home_validation_sha256=sha(HOUSES/'whole-home-validation.csv'),
                    file_inventory_sha256=sha(inventory_file), home_sources=records,
                    sha256=sha(directory/'signed-homes.bin'))
    (directory/'signed-homes.json').write_text(json.dumps(register, indent=2)+'\n')


def complete(staged, directory, clock):
    home_info = json.loads((staged/'signed-homes.json').read_text())
    if (home_info['ordered_home_ids'] != HOMES or sha(staged/'signed-homes.bin') != home_info['sha256']
            or sha(HOUSES/'file-inventory.csv') != home_info['file_inventory_sha256']
            or sha(HOUSES/'whole-home-validation.csv') != home_info['whole_home_validation_sha256']):
        raise ValueError('Residential staging or source inventory changed')
    homes = np.memmap(staged/'signed-homes.bin', dtype='<f8', mode='r', shape=(len(HOMES),N))
    services = [r for f in ('F1','F2') for r in csv_records(HERE/f'{f} service connections.csv')]
    meter_ids = [r['meter_id'] for r in services]
    customers = [r['customer_id'] for r in services]
    if (len(services) != 59 or len(set(meter_ids)) != 59
            or set(customers) != set(HOMES) | {v[0] for v in SITES.values()}):
        raise ValueError('Service assignment must cover all 59 unique sites')
    inputs = np.memmap(directory/'LOADS.bin', mode='w+', dtype='<f8', shape=(N,63))
    for i, entry in enumerate(home_info['home_sources']):
        column = customers.index(entry['home_id'])
        if meter_ids[column] != entry['meter_id']:
            raise ValueError('Residential service and meter IDs differ')
        inputs[:,column] = homes[i]
    annual = {}
    for year, (a,b) in YEAR_BOUNDS.items():
        net = homes[:,a:b]
        imported = sum(np.maximum(meter,0.).sum() for meter in net)/60
        exported = sum(np.maximum(-meter,0.).sum() for meter in net)/60
        net_kwh = float(net.sum()/60)
        if abs(net_kwh - (imported-exported)) > 1e-5:
            raise ValueError(f'{year}: residential net and directional energy differ')
        annual[year] = dict(minutes=b-a, residential_kwh=net_kwh,
                            residential_sum_meter_import_kwh=float(imported),
                            residential_sum_meter_export_kwh=float(exported))
    facilities = {}
    for label, (customer, filename, total) in SITES.items():
        path = FACILITIES / filename
        fields = [total] + (PORTS if label == 'public_ev' else [])
        values = read_series(path, fields, clock)
        if np.min(values) < 0:
            raise ValueError(f'{filename}: facility import or port power is negative')
        index = customers.index(customer)
        inputs[:,index] = values[0]
        source = dict(file=str(path.relative_to(ROOT)), sha256=sha(path), meter_id=meter_ids[index],
                      power_column=total, time_column=CLOCK_COLUMNS[0], rows=N)
        if label == 'public_ev':
            residual = float(np.max(np.abs(values[1:].sum(axis=0)-values[0])))
            if residual > 1e-6:
                raise ValueError('Charging-port powers do not reconcile to lot meter')
            inputs[:,59:] = values[1:].T
            source['maximum_port_sum_error_kw'] = residual
        facilities[label] = source
        for year,(a,b) in YEAR_BOUNDS.items():
            annual[year][label+'_kwh'] = float(values[0,a:b].sum()/60)
    inputs.flush()
    del inputs
    provenance = dict(scenario_id=SCENARIO, load_basis='56 released one-minute residential signed net meters and fixed-clock facility minute profiles.',
                      clock=dict(local_zone='UTC-08:00', first_utc_inclusive='2015-01-01T08:00:00Z',
                                 end_utc_exclusive='2018-01-01T08:00:00Z', minute_rows=N,
                                 quarter_hour_intervals=N//15, rows_per_fixed_local_day=1440),
                      household_equipment='Signed utility net power includes on-site PV, stationary storage and private EV use as assigned. The network receives each customer total exactly once.',
                      residential=home_info, facilities=facilities, annual_customer_energy=annual,
                      accounting='The mill meter includes process and river pumps. Four port powers allocate the separately metered public EV load across the three phase pairs.',
                      intermediate=dict(file='LOADS.bin', dtype='float64, little-endian', layout='row-major, headerless',
                                        sha256=sha(directory/'LOADS.bin'), rows=N, columns=meter_ids+PORTS,
                                        units='kW', sign='positive when importing'))
    (directory/'input-provenance.json').write_text(json.dumps(provenance, indent=2)+'\n')


def check_household_archive(directory):
    """Independent all-sample readback from the released NILMTK archive."""
    import h5py

    manifest = json.loads((directory/'input-provenance.json').read_text())
    source = manifest['intermediate']
    loads = np.memmap(directory/'LOADS.bin', mode='r', dtype='<f8', shape=(N,63))
    largest = 0.
    first_ns = pd.Timestamp('2015-01-01T08:00:00Z').value
    with h5py.File(ROOT/'final_dataset/synthoria.h5') as archive:
        for n, home in enumerate(HOMES, 1):
            column = source['columns'].index(f'SYN-M{home[-2:]}')
            dataset = archive[f'building{7+n}/elec/meter1/table']
            if len(dataset) != N:
                raise ValueError(f'{home}: incomplete NILMTK table')
            for a in range(0,N,CHUNK):
                b = min(N,a+CHUNK)
                data = dataset[a:b]
                times = first_ns + 60_000_000_000 * np.arange(a,b,dtype='int64')
                if not np.array_equal(data['index'],times):
                    raise ValueError(f'{home}: NILMTK UTC axis mismatch')
                error = float(np.max(abs(data['values_block_0'][:,0]/1000 - loads[a:b,column])))
                if not np.isfinite(error) or error > 1e-12:
                    raise ValueError(f'{home}: NILMTK meter mismatch ({error} kW)')
                largest = max(largest,error)
    report = dict(household_count=len(HOMES), meter_minutes=N*len(HOMES), minutes_per_meter=N,
                  maximum_difference_kw=largest,
                  method='Read all timestamp and signed meter-1 power samples directly from NILMTK buildings 8–63 in final_dataset/synthoria.h5, convert W to kW, and compare with LOADS.bin.',
                  load_sha256=sha(directory/'LOADS.bin'))
    if report['load_sha256'] != source['sha256']:
        raise ValueError('Load file differs from its input manifest')
    with TemporaryDirectory(dir=directory) as tmp:
        path = Path(tmp)/'residential-hdf5-crosscheck.json'
        path.write_text(json.dumps(report,indent=2)+'\n')
        path.replace(directory/path.name)
        manifest['residential_nilmtk_full_check'] = report
        path = Path(tmp)/'input-provenance.json'
        path.write_text(json.dumps(manifest,indent=2)+'\n')
        path.replace(directory/path.name)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output-dir', required=True, type=Path)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--stage-homes-only', action='store_true')
    mode.add_argument('--use-staged-homes', action='store_true')
    mode.add_argument('--check-household-hdf5', action='store_true',
                      help='Verify existing LOADS.bin against all 56 NILMTK home site meters; requires h5py')
    args = p.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    if args.check_household_hdf5:
        check_household_archive(args.output_dir)
        print('Verified all 56 released NILMTK site meters against LOADS.bin', flush=True)
        return
    clock = clock_labels()
    with TemporaryDirectory(dir=args.output_dir, prefix='fixed-inputs-') as temp:
        tmp = Path(temp)
        if not args.use_staged_homes:
            stage_homes(tmp, clock)
        if args.stage_homes_only:
            names = ['signed-homes.bin','signed-homes.json']
        else:
            complete(args.output_dir if args.use_staged_homes else tmp, tmp, clock)
            names = ['LOADS.bin','input-provenance.json']
        for name in names:
            (tmp/name).replace(args.output_dir/name)
    print('Prepared '+', '.join(names), flush=True)


if __name__ == '__main__':
    main()
