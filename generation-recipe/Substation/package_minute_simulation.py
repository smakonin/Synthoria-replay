"""Publish and verify the West Hydro minute operating series and all meter-voltage checks."""
import argparse
import csv
import gzip
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import shutil
import tempfile
from zoneinfo import ZoneInfo

import h5py
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ZONE = ZoneInfo('America/Vancouver')
YEARS = (2015, 2016, 2017)
START = int(datetime(2015, 1, 1, tzinfo=ZONE).timestamp())
END = int(datetime(2018, 1, 1, tzinfo=ZONE).timestamp())
N = (END - START) // 60
VFIELDS = ('ln_min_v', 'ln_max_v', 'll_min_v', 'll_max_v')
NORMAL = {240: (110, 125, 220, 250), 208: (112, 125, 194, 216), 600: (318, 360, 550, 625)}
TAPS = ('tap_position', 'tap_change', 'tap_next_change')
CHUNK = 8192
CONTROL = json.loads((HERE / 'transformer-flow-summary.json').read_text())['voltage_control']


def utc(i):
    return datetime.fromtimestamp(START + 60 * int(i), timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def ranges():
    for year in YEARS:
        a = (int(datetime(year, 1, 1, tzinfo=ZONE).timestamp()) - START) // 60
        b = (int(datetime(year + 1, 1, 1, tzinfo=ZONE).timestamp()) - START) // 60
        yield year, a, b


def read_csv(path):
    with path.open(encoding='utf-8-sig', newline='') as file:
        return list(csv.DictReader(file))


def write_rows(path, rows):
    with path.open('w', encoding='utf-8', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def sha(path):
    with path.open('rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()


def mapped(path, shape):
    if path.stat().st_size != 8 * int(np.prod(shape)):
        raise ValueError(f'{path} has unexpected length; expected shape {shape}')
    return np.memmap(path, dtype='<f8', mode='r', shape=shape)


def model_provenance():
    names = (
        'run_minute_simulation.py', 'prepare_minute_inputs.py', 'prepare_minute_network.py',
        'minute_power_flow.cpp', 'minute-engine-columns.txt', 'package_minute_simulation.py',
        'verify_minute_engine.py', 'validate_minute_engine.py', 'transformer_power_flow.py',
        'feeder_power_flow.py', 'study_transformer_losses.py', 'size_feeder_conductors.py',
        'size_station_transformer.py', 'West Hydro transformer sizing.json', 'feeder-conductors.csv',
        'feeder-conductor-summary.json', 'service-transformer-ratings.csv',
        'transformer-electrical-parameters.csv', 'transformer-flow-summary.json',
        'F1 service connections.csv', 'F2 service connections.csv',
    )
    return dict(model='West Hydro chronological power flow, version 1',
                source_paths_relative_to='Substation/',
                sha256={s: sha(HERE / s) for s in names},
                load_model='Facility minute profiles and residential hourly donor proxies',
                station_auxiliary_kw=0,
                control=dict(initial_tap=0, setpoint_v_on_120_base=CONTROL['setpoint_v_on_120_base'],
                             half_band_v=CONTROL['half_band_v'], step_pct=CONTROL['step_pct'],
                             minimum_tap=CONTROL['minimum_tap'], maximum_tap=CONTROL['maximum_tap'],
                             delay_seconds=60, maximum_steps_per_minute=1, reset_at_new_year=False))


def series_csv(path, mat, columns, start):
    """Write the annual SCADA-style series and read it back against the engine output."""
    with gzip.GzipFile(filename=str(path), mode='wb', compresslevel=1, mtime=0) as out:
        for pos in range(0, len(mat), CHUNK):
            view = mat[pos:pos + CHUNK]
            frame = pd.DataFrame(view, columns=columns)
            for name in TAPS:
                frame[name] = frame[name].astype(np.int8)
            frame.insert(0, 'interval_start_utc', pd.date_range(
                utc(start + pos), periods=len(frame), freq='min').strftime('%Y-%m-%dT%H:%M:%SZ'))
            frame.to_csv(out, header=pos == 0, index=False, float_format='%.9f')
    pos = 0
    for frame in pd.read_csv(path, chunksize=50000):
        given = pd.DatetimeIndex(pd.to_datetime(frame.pop('interval_start_utc'), utc=True)).as_unit('s').asi8
        expected = START + 60 * np.arange(start + pos, start + pos + len(frame))
        vals = frame[columns].to_numpy(dtype='float64')
        if not np.array_equal(given, expected) or not np.allclose(vals, mat[pos:pos + len(vals)],
                                                                   rtol=0, atol=5.2e-10):
            raise ValueError(f'Annual CSV readback differs at row {pos} in {path}')
        pos += len(vals)
    if pos != len(mat):
        raise ValueError(f'Annual CSV row count mismatch for {path}')


def energy_stats(series, columns, start):
    v = {c: series[:, j] for j, c in enumerate(columns)}
    if not np.isfinite(series).all():
        raise ValueError('Non-finite station or feeder result')
    record = dict(minutes=len(series), first_utc=utc(start), last_utc=utc(start + len(series) - 1))
    if any(np.any(v[c] < -1e-10) for c in columns if c.endswith('_loss_kw')):
        raise ValueError('Negative physical active-power loss')
    for c in columns:
        if c.endswith('_kw'):
            record[c[:-3] + '_kwh'] = np.sum(v[c], dtype=np.float64) / 60
    for key in ['station_source_kw','f1_head_kw','f2_head_kw']:
        p = v[key]
        stem = key[:-3]
        record[stem + '_import_kwh'] = np.maximum(p, 0).sum() / 60
        record[stem + '_export_kwh'] = np.maximum(-p, 0).sum() / 60
        for label, where in [('peak',np.argmax(p)), ('minimum',np.argmin(p))]:
            record[f'{stem}_{label}_kw'] = p[where]
            record[f'{stem}_{label}_utc'] = utc(start + where)
    losses = [c for c in columns if c.endswith('_loss_kw')]
    record['network_loss_kwh'] = sum(record[c[:-3] + '_kwh'] for c in losses)
    error = v['station_source_kw'] - v['station_core_loss_kw'] - v['station_winding_loss_kw']
    error = error - v['f1_head_kw'] - v['f2_head_kw']
    residuals = {'station': error}
    for f in ('f1', 'f2'):
        residuals[f] = v[f + '_head_kw'] - v[f + '_customer_kw'] - v[f + '_conductor_loss_kw'] - (
            v[f + '_service_core_loss_kw'] + v[f + '_service_winding_loss_kw'])
    for label, res in residuals.items():
        largest = float(np.max(abs(res)))
        if largest > 1e-5:
            raise ValueError(f'{label} minute power balance residual of {largest} kW')
        record[label + '_max_abs_balance_residual_kw'] = largest
    t, d, scheduled = (v[c] for c in TAPS)
    if (any(np.any(x != np.trunc(x)) for x in (t,d,scheduled)) or
        np.any(abs(t) > CONTROL['maximum_tap']) or np.any(abs(d) > 1) or np.any(abs(scheduled) > 1) or
        np.any(np.diff(t) != d[1:]) or np.any(d[1:] != scheduled[:-1])):
        raise ValueError('Tap sequence violates the one-step chronological control')
    if start == 0 and (t[0] != CONTROL['initial_tap_per_case'] or d[0] != 0):
        raise ValueError('Unexpected initial tap')
    bus = v['bus_120v_base']
    lo = CONTROL['setpoint_v_on_120_base'] - CONTROL['half_band_v']
    hi = CONTROL['setpoint_v_on_120_base'] + CONTROL['half_band_v']
    record.update(tap_operations=int(np.count_nonzero(d)), tap_up=int((d > 0).sum()),
                  tap_down=int((d < 0).sum()), tap_min=int(t.min()), tap_max=int(t.max()),
                  station_bus_below_band_minutes=int((bus < lo).sum()),
                  station_bus_above_band_minutes=int((bus > hi).sum()),
                  station_bus_120base_min_v=bus.min(), station_bus_120base_max_v=bus.max(),
                  station_peak_loading_pct=v['station_loading_pct'].max())
    return record


def write_power(stage, mat, columns):
    records = []
    for year, a, b in ranges():
        series_csv(stage / f'west-hydro-power-{year}.csv.gz', mat[a:b], columns, a)
        records.append(dict(period=year, **energy_stats(mat[a:b], columns, a)))
    records.append(dict(period='2015-2017', **energy_stats(mat, columns, 0)))
    write_rows(stage / 'energy-and-taps.csv', records)
    j = {k:columns.index(k) for k in (*TAPS,'bus_120v_base')}
    with (stage / 'tap-events.csv').open('w', newline='') as dest:
        writer = csv.writer(dest)
        writer.writerow(('effective_utc','previous_tap','new_tap','step_direction','previous_bus_120base_v','new_bus_120base_v'))
        for i in np.flatnonzero(mat[:, j['tap_change']]):
            t, delta = (int(mat[i, j[k]]) for k in ('tap_position','tap_change'))
            writer.writerow((utc(i), t - delta, t, delta, mat[i-1, j['bus_120v_base']], mat[i, j['bus_120v_base']]))
    return records


def blank_stats(size):
    return {'extrema': np.tile([np.inf,-np.inf,np.inf,-np.inf],(size,1)),
            'at': np.zeros((size,4),dtype='int64'), 'counts': np.zeros((size,5),dtype='int64')}


def accumulate(stats, block, start, flags, bad):
    stats['counts'][:,:4] += flags.sum(axis=0)
    stats['counts'][:,4] += bad.sum(axis=0)
    meters = np.arange(block.shape[1])
    for k in range(4):
        arr = block[:,:,k]
        idx = np.argmin(arr,axis=0) if k % 2 == 0 else np.argmax(arr,axis=0)
        val = arr[idx,meters]
        use = val < stats['extrema'][:,k] if k % 2 == 0 else val > stats['extrema'][:,k]
        stats['extrema'][use,k] = val[use]
        stats['at'][use,k] = start + idx[use]


def voltage_rows(services, stats, limits, n, period):
    for m, service in enumerate(services):
        row = {'period':period}
        row.update({c:service[c] for c in ('meter_id','customer_id','feeder_id','transformer_id')})
        row.update(minutes=n, outside_normal_minutes=int(stats['counts'][m,4]),
                   within_normal_minutes=n-int(stats['counts'][m,4]))
        for k, name in enumerate(VFIELDS):
            row['normal_' + name] = limits[m,k]
            row[name] = stats['extrema'][m,k]
            row[name[:-2] + '_utc'] = utc(stats['at'][m,k])
            row[name[:-2] + '_violation_minutes'] = int(stats['counts'][m,k])
        yield row


def write_voltages(stage, voltage, services):
    nm = len(services)
    lim = np.array([NORMAL[int(s['secondary_voltage_ll_v'])] for s in services])
    path = stage / 'meter-voltages.h5'
    yearly_rows, total, event_count, any_by_year = [], blank_stats(nm), 0, {}
    with h5py.File(path, 'w') as out, gzip.GzipFile(
            filename=str(stage / 'meter-voltage-exceptions.csv.gz'), mode='wb', compresslevel=1, mtime=0) as log:
        log.write(b'interval_start_utc,meter_id,ln_min_v,ln_max_v,ll_min_v,ll_max_v,ln_low,ln_high,ll_low,ll_high\n')
        axis = out.create_group('axes')
        time = axis.create_dataset('interval_start_utc', data=np.arange(START, END, 60, dtype='<i8'),
                                   compression='gzip', compression_opts=1, shuffle=True)
        time.attrs['units'] = 'seconds since 1970-01-01T00:00:00Z'
        time.make_scale('interval_start_utc')
        for name in ('meter_id','customer_id','feeder_id','transformer_id'):
            axis.create_dataset(name, data=np.array([s[name].encode() for s in services]))
        axis['meter_id'].make_scale('meter_id')
        bound = axis.create_dataset('voltage_field', data=np.array(VFIELDS,dtype='S8'))
        bound.make_scale('voltage_field')
        limits = out.create_dataset('normal_service_limits_v', data=lim)
        limits.dims[0].attach_scale(axis['meter_id'])
        limits.dims[1].attach_scale(bound)
        mag = out.create_dataset('meter_voltage_v', (N,nm,4), dtype='<f8', chunks=(min(512,N),nm,4),
            shuffle=True, compression='gzip', compression_opts=1, fletcher32=True)
        for i, obj in enumerate((time,axis['meter_id'],bound)):
            mag.dims[i].label = obj.name.rsplit('/',1)[1]
            mag.dims[i].attach_scale(obj)
        mag.attrs['units'] = 'V RMS'
        mag.attrs['description'] = 'Extrema over energized legs or line pairs at each billing meter during each solved minute'
        out.attrs['timezone_for_local_years'] = 'America/Vancouver'
        out.attrs['interval_seconds'] = 60
        for year, a, b in ranges():
            stats = blank_stats(nm)
            any_minutes = 0
            for i in range(a, b, CHUNK):
                block = voltage[i:min(i+CHUNK,b)]
                if not np.isfinite(block).all() or (block[:,:,0] > block[:,:,1]).any() or (block[:,:,2] > block[:,:,3]).any():
                    raise ValueError(f'Invalid voltage extrema at {utc(i)}')
                mag[i:i+len(block)] = block
                flags = np.empty(block.shape, dtype=bool)
                flags[:,:,::2] = block[:,:,::2] < lim[:,::2]
                flags[:,:,1::2] = block[:,:,1::2] > lim[:,1::2]
                bad = flags.any(axis=2)
                any_minutes += np.any(bad,axis=1).sum()
                for t,m in zip(*np.nonzero(bad)):
                    values = [utc(i+t), services[m]['meter_id'], *map(str,block[t,m]), *map(str,flags[t,m].astype(int))]
                    log.write((','.join(values)+'\n').encode())
                accumulate(stats, block, i, flags, bad)
                accumulate(total, block, i, flags, bad)
            any_by_year[year] = int(any_minutes)
            event_count += int(stats['counts'][:,4].sum())
            yearly_rows += list(voltage_rows(services,stats,lim,b-a,year))
    whole = list(voltage_rows(services,total,lim,N,'2015-2017'))
    if event_count != sum(r['outside_normal_minutes'] for r in whole):
        raise ValueError('Annual and combined violation counts disagree')
    write_rows(stage / 'meter-voltage-checks.csv', [*yearly_rows,*whole])
    # Reopen and read the complete compressed array, including HDF5 chunk checksums.
    with h5py.File(path, 'r') as saved:
        for pos in range(0,N,CHUNK):
            if not np.array_equal(saved['meter_voltage_v'][pos:pos+CHUNK], voltage[pos:pos+CHUNK]):
                raise ValueError(f'Lossless meter readback failed at {utc(pos)}')
    return dict(meter_count=nm, meter_minutes=N*nm, outside_normal_meter_minutes=event_count,
                meters_with_exceptions=[r['meter_id'] for r in whole if r['outside_normal_minutes']],
                minutes_with_any_exception_by_local_year=any_by_year)


def package(work_dir, output_dir):
    columns = (HERE / 'minute-engine-columns.txt').read_text().splitlines()
    services = [r for f in ('F1','F2') for r in read_csv(HERE / f'{f} service connections.csv')]
    if len({r['meter_id'] for r in services}) != 59 or len(services) != 59:
        raise ValueError('Expected 59 registered meter IDs')
    source = json.loads((work_dir / 'input-provenance.json').read_text())
    if source['intermediate']['columns'][:len(services)] != [r['meter_id'] for r in services]:
        raise ValueError('Meter order differs from the input provenance')
    series = mapped(work_dir / 'SERIES.bin', (N,len(columns)))
    volts = mapped(work_dir / 'VOLTAGES.bin', (N,len(services),4))
    if not output_dir.parent.exists():
        output_dir.parent.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix='.minute-package-', dir=output_dir.parent) as temp:
        stage = Path(temp)
        for filename in ('input-provenance.json', 'independent-validation.json'):
            if filename == 'input-provenance.json' or (work_dir / filename).exists():
                shutil.copy2(work_dir / filename, stage / filename)
        with ThreadPoolExecutor(max_workers=1) as pool:
            power = pool.submit(write_power, stage, series, columns)
            checks = write_voltages(stage, volts, services)
            stats = power.result()
        for record in stats[:-1]:
            original = source['annual_customer_energy'][str(record['period'])]
            expected_f2 = sum(original[k] for k in ('residential_kwh','grasshoppers_kwh','public_ev_kwh'))
            if (record['minutes'] != original['minutes'] or
                abs(record['f1_customer_kwh'] - original['mill_kwh']) > 1e-4 or
                abs(record['f2_customer_kwh'] - expected_f2) > 1e-4):
                raise ValueError(f"Annual input energy mismatch in {record['period']}")
        manifest = dict(first_interval_utc=utc(0), last_interval_utc=utc(N-1),
            exclusive_end_utc=utc(N), interval_seconds=60, intervals=N,
            local_years='America/Vancouver', power_unit='kW', reactive_power_unit='kvar',
            annual_energy_unit='kWh', sign='Positive active power imports from the upstream side. Physical losses are nonnegative.',
            power_csv_precision='Nine decimals for analog channels. Tap fields are integer steps.',
            meter_hdf5='Lossless IEEE float64 array /meter_voltage_v, ordered by /axes/interval_start_utc (Unix seconds), /axes/meter_id and /axes/voltage_field. Meter voltage only. The site power totals in final_dataset/synthoria.h5 have a separate NILMTK layout.',
            voltage_bounds='At each instant the minimum and maximum are over all energized line-neutral or line-line pairs. Locations of the extrema can change between samples. Normal thresholds are inclusive. Exceptions count a given meter-minute once even when multiple tests fail.',
            annual_and_entire_period=stats, voltage_checks=checks, network_model=model_provenance(),
            files={p.name:{'bytes':p.stat().st_size, 'sha256':sha(p)} for p in sorted(stage.iterdir())})
        summary = stage / 'simulation-summary.json'
        summary.write_text(json.dumps(manifest, indent=2, allow_nan=False,default=float)+'\n')
        output_dir.mkdir(exist_ok=True)
        for file in sorted(stage.iterdir(),key=lambda x:x.name==summary.name):
            os.replace(file,output_dir/file.name)
    print(f'Published {N:,} intervals and {N*len(services):,} meter-minutes to {output_dir}',flush=True)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work-dir',type=Path,required=True)
    parser.add_argument('--output-dir',type=Path,default=HERE/'Generated'/'2015-2017')
    args=parser.parse_args()
    package(args.work_dir,args.output_dir)
