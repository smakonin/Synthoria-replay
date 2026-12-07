"""Audit the controlled F2 transformer changes against both published DS21 archives."""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import h5py
import numpy as np

HERE = Path(__file__).resolve().parent
ORIGINAL = HERE / 'Archive/DS21-before-F2-resize'
RESIZED = HERE / 'Archive/DS21-before-tap-adjustment'
N = 1_578_240
START = 1420099200
STOCK_KVA = (25, 50, 75, 100)
LIMITS = {240: (110, 125, 220, 250), 208: (112, 125, 194, 216), 600: (318, 360, 550, 625)}
FIELDS = ('ln_min_v', 'ln_max_v', 'll_min_v', 'll_max_v')


def read_rows(path):
    with path.open(newline='') as f:
        return list(csv.DictReader(f))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sample(table, axis):
    records = table[:]
    require(np.array_equal(records['index'], axis), f'UTC mismatch in {table.name}')
    data = records['values_block_0'][:, 0]
    require(np.isfinite(data).all(), f'Nonfinite data in {table.name}')
    return data


def audit_release(folder, rating_file):
    info = json.loads((folder/'simulation-summary.json').read_text())
    inputs = json.loads((folder/'input-provenance.json').read_text())
    ratings = {r['transformer_id']: r for r in read_rows(rating_file)}
    services = {m: r for r in ratings.values() for m in r['meter_ids'].split('|')}
    require(len(services) == 59 and len(ratings) == 18, 'Service registry is incomplete')
    rows = {r['meter_id']: r for r in read_rows(folder/'meter-voltage-checks.csv') if r['period'] == '2015-2017'}
    axis = (START + np.arange(N, dtype=np.int64)*60)*1_000_000_000
    stored_exceptions = {(r['timestamp_utc'],r['meter_id']) for r in read_rows(folder/'meter-voltage-exceptions.csv')}
    mapping = info['nilmtk']['building_map']
    exceptions = set()
    boundary = {}
    extrema = {}
    extrema_utc = {}
    counter = {}
    with h5py.File(folder/'west-hydro.h5') as store:
        for b, entry in mapping.items():
            site = entry['site']
            path = '/building' + b + '/elec/'
            if site not in services:
                for meter, channel in entry['channels'].items():
                    name = channel['name']
                    if name.endswith('_kw') or name == 'tap_position':
                        values = sample(store[path + 'meter' + meter + '/table'], axis)
                        boundary[name] = values if name == 'tap_position' else values / 1000
                continue
            thresholds = LIMITS[int(services[site]['secondary_voltage_ll_v'])]
            outside = np.zeros(N,dtype=bool)
            extrema[site] = {}
            extrema_utc[site] = {}
            for meter, channel in entry['channels'].items():
                name = channel['name']
                field = FIELDS.index(name)
                v = sample(store[path + 'meter' + meter + '/table'], axis)
                minimum = name.endswith('_min_v')
                i = int(np.argmin(v) if minimum else np.argmax(v))
                extreme = float(v[i])
                require(extreme == float(rows[site][name]), f'{site}: {name} disagrees with voltage CSV')
                utc = datetime.fromtimestamp(START+i*60,tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
                require(utc == rows[site][name[:-1]+'utc'], f'{site}: {name} extremum timestamp mismatch')
                outside |= (v < thresholds[field]) if minimum else (v > thresholds[field])
                extrema[site][name] = extreme
                extrema_utc[site][name] = utc
            counter[site] = int(outside.sum())
            require(counter[site] == int(rows[site]['outside_normal_minutes']), f'{site}: exception count')
            for i in np.flatnonzero(outside):
                dt = datetime.fromtimestamp(START+int(i)*60, tz=timezone.utc)
                exceptions.add((dt.strftime('%Y-%m-%dT%H:%M:%SZ'),site))
    require(set(counter) == set(services) == set(rows), 'Not all 59 services were audited')
    require(exceptions == stored_exceptions, 'Exception ledger differs from independent scan')
    energy = {name: float(x.sum()/60) for name,x in boundary.items() if name.endswith('_kw')}
    residual = boundary['station_source_kw'] - boundary['f1_customer_kw'] - boundary['f2_customer_kw']
    losses = [name for name in energy if name.endswith('_loss_kw')]
    for name in losses:
        residual -= boundary[name]
    balance_error = float(abs(residual).max())
    require(balance_error < 1e-6, f'Power balance residual {balance_error} kW')
    taps = int(np.count_nonzero(np.diff(boundary['tap_position'])))
    require(taps == len(read_rows(folder/'tap-events.csv')), 'Tap log differs from position history')
    assets = {r['asset_id']: r for r in read_rows(folder/'asset-loading-checks.csv')}
    require(len(assets)==262 and len(boundary)==14, 'Unexpected asset or power-field count')
    period = dict(station_source_mwh=energy['station_source_kw']/1000,
                  f1_head_mwh=energy['f1_head_kw']/1000, f2_head_mwh=energy['f2_head_kw']/1000,
                  f2_service_core_mwh=energy['f2_service_core_loss_kw']/1000,
                  f2_service_winding_mwh=energy['f2_service_winding_loss_kw']/1000,
                  network_loss_mwh=sum(energy[k] for k in losses)/1000,
                  station_peak_kw=float(boundary['station_source_kw'].max()),
                  tap_operations=taps, maximum_balance_residual_kw=balance_error,
                  out_of_range_meter_minutes=len(exceptions),
                  distinct_out_of_range_minutes=len({t for t, _ in exceptions}),
                  meters_with_exceptions={site: count for site, count in sorted(counter.items()) if count},
                  h01_voltage_v=extrema['SYN-M01'],
                  assets_above_80pct={k: dict(peak_loading_pct=float(r['peak_loading_pct']),
                                              minutes=int(r['minutes_above_80pct']))
                                      for k,r in assets.items() if int(r['minutes_above_80pct'])},
                  assets_above_nameplate=[k for k,r in assets.items() if int(r['minutes_above_nameplate'])])
    customer = [boundary['f1_customer_kw'], boundary['f2_customer_kw']]
    return dict(period=period, ratings=ratings, services=services, assets=assets,
                extrema=extrema, extrema_utc=extrema_utc,
                customer=customer, exceptions=exceptions, taps=boundary['tap_position'],
                load_sha256=inputs['intermediate']['sha256'], summary_sha256=sha(folder/'simulation-summary.json'))


def comparison(before, after):
    require(before['load_sha256'] == after['load_sha256'], 'Different customer input file')
    for old, new in zip(before['customer'],after['customer']):
        require(np.array_equal(old,new), 'Feeder customer power differs between runs')
    require(set(before['assets']) == set(after['assets']), 'Asset set differs between runs')
    require(set(before['ratings']) == set(after['ratings']), 'Bank ID set differs between runs')
    changes = []
    for bank, prior in before['ratings'].items():
        current = after['ratings'][bank]
        for field in ('customer_ids','meter_ids','primary_circuit_nominal_kv_ll','secondary_voltage_ll_v',
                      'secondary_voltage_ln_v','secondary_phases','secondary_connection'):
            require(prior[field] == current[field], f'{bank}: changed {field}')
        a, b = before['assets'][bank], after['assets'][bank]
        old_kva, new_kva = float(prior['nameplate_kva']), float(current['nameplate_kva'])
        if old_kva == new_kva:
            require(not int(a['minutes_above_nameplate']), f'{bank}: unresolved prior overload')
            continue
        require(prior['service_class']=='residential' and int(a['minutes_above_nameplate'])>0,
                f'{bank}: changed an out-of-scope bank')
        target = float(prior['target_loading_fraction'])
        peak_before = float(a['peak_loading_pct'])
        required_kva = old_kva * peak_before / (100*target)
        require(new_kva == next(size for size in STOCK_KVA if size>=required_kva), f'{bank}: nameplate choice')
        require(float(b['peak_loading_pct']) <= 100*target and int(b['minutes_above_80pct'])==0,
                f'{bank}: replacement missed winding-current target')
        changes.append(dict(transformer_id=bank, homes=current['customer_ids'].split('|'),
                            old_kva=old_kva, old_peak_pct=peak_before, minimum_kva_at_target=required_kva,
                            new_kva=new_kva, new_peak_pct=float(b['peak_loading_pct']),
                            minutes_above_nameplate_before=int(a['minutes_above_nameplate']),
                            minutes_above_nameplate_after=int(b['minutes_above_nameplate'])))
    require(len(changes)==4, 'Expected four replacements')
    require(not after['period']['assets_above_nameplate'], 'Remaining equipment overload')
    old_events, new_events = before['exceptions'], after['exceptions']
    return dict(input_sha256=before['load_sha256'],
                verification='Same signed 59-meter/four-port input and identical F1 and F2 customer power at every minute. Both published network HDF5 files independently scanned for service voltage and station energy balance. Event counts and voltage extrema matched the released CSVs.',
                minutes_per_meter=N, meters=59, meter_minutes_audited_per_run=N*59,
                stock_pole_kva=list(STOCK_KVA), original_summary_sha256=before['summary_sha256'],
                resized_summary_sha256=after['summary_sha256'], resized_banks=changes,
                before=before['period'], after=after['period'],
                different_applied_tap_minutes=int(np.count_nonzero(before['taps'] != after['taps'])),
                different_tap_movement_minutes=int(np.count_nonzero(np.diff(before['taps']) != np.diff(after['taps']))),
                same_exception_meter_minutes=len(old_events & new_events),
                removed_exception_meter_minutes=sorted(old_events-new_events),
                added_exception_meter_minutes=sorted(new_events-old_events))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--before',type=Path,default=ORIGINAL/'release')
    p.add_argument('--after',type=Path,default=RESIZED/'release')
    p.add_argument('--before-ratings',type=Path,default=ORIGINAL/'model/service-transformer-ratings.csv')
    p.add_argument('--after-ratings',type=Path,default=RESIZED/'model/service-transformer-ratings.csv')
    p.add_argument('--output',type=Path,default=HERE/'DS21-F2-resize-comparison.json')
    args = p.parse_args()
    result = comparison(audit_release(args.before,args.before_ratings), audit_release(args.after,args.after_ratings))
    args.output.write_text(json.dumps(result,indent=2,allow_nan=False)+'\n')
