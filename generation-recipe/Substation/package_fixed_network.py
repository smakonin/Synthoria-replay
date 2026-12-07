"""Publish and read back DS21 standard-time power, voltage, loading and event records."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from fixed_network_hdf import write_network_hdf
from package_minute_simulation import (
    HERE, START, N, CONTROL, NORMAL, VFIELDS, accumulate, blank_stats, energy_stats,
    mapped, model_provenance, ranges, read_csv, sha, utc, voltage_rows, write_rows,
)

FIXED = timezone(timedelta(hours=-8))
PREFIX = ('timestamp_utc', 'datetime_local')


def stamp(minute):
    t = datetime.fromtimestamp(START + 60 * int(minute), timezone.utc)
    return {PREFIX[0]: t.strftime('%Y-%m-%dT%H:%M:%SZ'),
            PREFIX[1]: t.astimezone(FIXED).isoformat(sep=' ')}


def minute_csvs(directory, writer, raw_path, samples, labels, stem):
    for year, a, b in ranges():
        path = directory / f'{stem}-{year}.csv'
        with path.open('wb') as stream:
            stream.write((','.join([*PREFIX, *labels])+'\n').encode())
            stream.flush()
            subprocess.run([writer, raw_path, str(len(labels)), str(a), str(b)],
                           stdout=stream, check=True)
        start = a
        # Compare the actual human-readable strings, values and order, including summer dates.
        for chunk in pd.read_csv(path, chunksize=8192):
            if chunk.columns.tolist() != [*PREFIX, *labels]:
                raise ValueError(f'{path.name}: fields differ')
            end = start + len(chunk)
            idx = (START + 60 * np.arange(start,end)).astype('datetime64[s]')
            utc_text = np.char.add(np.datetime_as_string(idx,unit='s'),'Z')
            local_iso = np.datetime_as_string(idx-np.timedelta64(8,'h'),unit='s')
            local_text = np.char.add(np.char.replace(local_iso,'T',' '),'-08:00')
            if not np.array_equal(chunk[PREFIX[0]],utc_text) or not np.array_equal(chunk[PREFIX[1]],local_text):
                raise ValueError(f'{path.name}: UTC or fixed local clock differs at {start}')
            if not np.allclose(chunk.iloc[:,2:].to_numpy(), samples[start:end], rtol=0, atol=5.3e-10):
                raise ValueError(f'{path.name}: CSV differs from engine output at {start}')
            start = end
        if start != b:
            raise ValueError(f'{path.name}: incomplete year')


def meter_checks(stage, volts, services):
    limits = np.array([NORMAL[int(s['secondary_voltage_ll_v'])] for s in services])
    whole = blank_stats(len(services))
    rows, unique, total_bad = [], {}, 0
    with (stage/'meter-voltage-exceptions.csv').open('w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow([*PREFIX,'meter_id',*VFIELDS,'ln_low','ln_high','ll_low','ll_high'])
        for year, a, b in ranges():
            yearly, unique[year] = blank_stats(len(services)), 0
            for offset in range(a,b,8192):
                v = volts[offset:min(offset+8192,b)]
                if not np.isfinite(v).all() or np.any(v[:,:,::2]>v[:,:,1::2]):
                    raise ValueError('Invalid meter voltage interval')
                flags = np.empty(v.shape,dtype=bool)
                flags[:,:,::2] = v[:,:,::2] < limits[:,::2]
                flags[:,:,1::2] = v[:,:,1::2] > limits[:,1::2]
                bad = flags.any(axis=2)
                unique[year] += int(np.any(bad,axis=1).sum())
                for j,k in zip(*np.nonzero(bad)):
                    writer.writerow([*stamp(offset+j).values(),services[k]['meter_id'],*v[j,k],*flags[j,k].astype(int)])
                total_bad += int(bad.sum())
                for stats in (yearly,whole):
                    accumulate(stats,v,offset,flags,bad)
            rows.extend(dict(**stamp(a),**r) for r in voltage_rows(services,yearly,limits,b-a,year))
    total = list(voltage_rows(services,whole,limits,N,'2015-2017'))
    rows.extend(dict(**stamp(0),**r) for r in total)
    if total_bad != sum(r['outside_normal_minutes'] for r in total):
        raise ValueError('Exception counts do not reconcile')
    write_rows(stage/'meter-voltage-checks.csv',rows)
    return dict(meter_minutes=N*len(services), meters_with_exceptions={
        r['meter_id']:r['outside_normal_minutes'] for r in total if r['outside_normal_minutes']},
        outside_normal_meter_minutes=total_bad, distinct_minutes_by_year=unique)


def package(work, destination, writer):
    if destination.exists():
        raise FileExistsError(f'Choose a new release directory: {destination}')
    destination.parent.mkdir(parents=True, exist_ok=True)
    columns = (HERE/'minute-engine-columns.txt').read_text().splitlines()
    services = read_csv(HERE/'F1 service connections.csv') + read_csv(HERE/'F2 service connections.csv')
    ratings = {r['transformer_id']: float(r['nameplate_kva'])
               for r in read_csv(HERE/'service-transformer-ratings.csv')}
    if any(ratings[s['transformer_id']] != float(s['transformer_nameplate_kva']) for s in services):
        raise ValueError('Service-map rating differs from the electrical model')
    labels = [s['meter_id']+'__'+v for s in services for v in VFIELDS]
    inputs = json.loads((work/'input-provenance.json').read_text())
    if inputs['scenario_id'] != 'fixed-utc-08-released-homes' or (
        inputs['intermediate']['columns'][:59] != [s['meter_id'] for s in services]):
        raise ValueError('Incorrect scenario or meter order')
    series = mapped(work/'SERIES.bin',(N,len(columns)))
    volts = mapped(work/'VOLTAGES.bin',(N,59,4))
    with TemporaryDirectory(prefix='.ds21-',dir=destination.parent) as scratch:
        stage = Path(scratch)/'west-hydro'
        stage.mkdir()
        for filename in ('input-provenance.json','independent-validation.json','residential-hdf5-crosscheck.json'):
            shutil.copyfile(work/filename,stage/filename)
        model = model_provenance()
        with ThreadPoolExecutor(max_workers=2) as pool:
            hdf = pool.submit(write_network_hdf,stage,series,volts,columns,services,model['control'])
            voltage_csv = pool.submit(minute_csvs,stage,writer,work/'VOLTAGES.bin',
                                      volts.reshape(N,-1),labels,'meter-voltages')
            minute_csvs(stage,writer,work/'SERIES.bin',series,columns,'west-hydro-power')
            voltage_stats = meter_checks(stage,volts,services)
            voltage_csv.result()
            hdf_stats = hdf.result()
        periods = [(y,a,b) for y,a,b in ranges()] + [('2015-2017',0,N)]
        records = [dict(**stamp(a),period=y,**energy_stats(series[a:b],columns,a)) for y,a,b in periods]
        for r in records[:3]:
            e = inputs['annual_customer_energy'][str(r['period'])]
            if abs(r['f1_customer_kwh']-e['mill_kwh']) > 1e-4 or abs(r['f2_customer_kwh']-(
                    e['residential_kwh']+e['grasshoppers_kwh']+e['public_ev_kwh'])) > 1e-4:
                raise ValueError('Fixed-clock energy fails to reconcile to input meters')
        write_rows(stage/'energy-and-taps.csv',records)
        changes, positions, bus = [series[:,columns.index(k)] for k in ('tap_change','tap_position','bus_120v_base')]
        with (stage/'tap-events.csv').open('w',newline='') as f:
            out=csv.writer(f)
            out.writerow([*PREFIX,'previous_tap','new_tap','step_direction','previous_bus_120base_v','new_bus_120base_v'])
            for i in np.flatnonzero(changes):
                out.writerow([*stamp(i).values(),int(positions[i-1]),int(positions[i]),int(changes[i]),bus[i-1],bus[i]])
        assets = read_csv(work/'rating-results.csv')
        if len(assets)!=262 or len({r['asset_id'] for r in assets})!=262:
            raise ValueError('Expected 243 conductors, 18 service banks and one shared station transformer')
        write_rows(stage/'asset-loading-checks.csv',[dict(**stamp(int(r['peak_minute'])),**r) for r in assets])
        nameplate = [r['asset_id'] for r in assets if int(r['minutes_above_nameplate'])>0]
        model['load_model'] = 'Released signed residential net-meter W / 1000 and aligned facility kW'
        model['model'] = 'West Hydro fixed UTC−08:00 DS21'
        model['service_transformer_nameplate_kva'] = ratings
        for n in ('prepare_fixed_minute_inputs.py','package_fixed_network.py','fixed_network_hdf.py',
                  'write_fixed_minute_csv.cpp','size_service_transformers.py','f2-transformer-resize.csv'):
            model['sha256'][n]=sha(HERE/n)
        summary = dict(scenario_id=inputs['scenario_id'], local_timezone='UTC-08:00 fixed',
                       first_utc=utc(0), exclusive_end_utc=utc(N), minutes=N, meter_count=len(services),
                       voltage_checks=voltage_stats, assets_exceeding_continuous_rating=nameplate,
                       annual_and_entire_period=records, network_model=model,
                       voltage_limits_v={str(k):dict(zip(VFIELDS,v)) for k,v in NORMAL.items()},
                       csv_units='kW, kvar and V; nine fractional digits in minute series. Positive kW is import.',
                       data_precision='Separate NILMTK archive retains full precision. Normal-range checks precede CSV rounding.',
                       nilmtk=hdf_stats, files={p.name:dict(bytes=p.stat().st_size,sha256=sha(p)) for p in sorted(stage.iterdir())})
        (stage/'simulation-summary.json').write_text(json.dumps(summary,indent=2,default=float,allow_nan=False)+'\n')
        stage.rename(destination)
    return destination


if __name__ == '__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--work-dir',type=Path,required=True)
    p.add_argument('--output-dir',type=Path,required=True)
    p.add_argument('--csv-writer',type=Path,required=True)
    args=p.parse_args()
    print(package(args.work_dir,args.output_dir,args.csv_writer.resolve()),flush=True)
