"""Prepare chronological customer powers for the West Hydro minute simulation."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from size_feeder_conductors import read_network, table
from size_station_transformer import FACILITIES, HERE, PLACEMENT, ROOT, ZONE, proxy_for_donor, sha256


SITES = {'mill': 'SYN-MILL01', 'grasshoppers': 'SYN-GAS01', 'public_ev': 'SYN-EV01'}
PORTS = [f'port_{i}_kw' for i in range(1, 5)]
HOUR_BLOCK = 168


def read_sites(minutes, reference):
    """Use each facility's site meter once and retain public port powers for the phase model."""
    values = {}
    for site, (relative, time_col, power_col) in FACILITIES.items():
        path = ROOT / relative
        if sha256(path) != reference[site]['sha256']:
            raise ValueError(f'{site}: facility file differs from the station reference')
        cols = [power_col] + (PORTS if site == 'public_ev' else [])
        power = np.empty((len(minutes), len(cols)))
        offset = 0
        for chunk in pd.read_csv(path, usecols=[time_col, *cols], chunksize=120000):
            end = offset + len(chunk)
            utc = pd.DatetimeIndex(pd.to_datetime(chunk[time_col], utc=True))
            if not utc.equals(minutes[offset:end]):
                raise ValueError(f'{site}: missing, repeated or misordered interval in rows {offset}–{end}')
            power[offset:end] = chunk[cols].to_numpy(dtype=float)
            offset = end
        if offset != len(minutes) or not np.isfinite(power).all() or power.min() < 0:
            raise ValueError(f'{site}: invalid coverage or import power')
        if site == 'public_ev' and not np.allclose(power[:, 0], power[:, 1:].sum(axis=1), rtol=0, atol=5e-8):
            raise ValueError('Public charging port powers do not add to the lot meter')
        values[site] = power
    return values


def home_proxies(hue_dir, minutes, station):
    """Apply the established local-hour HUE calendar and independently check its coverage."""
    placement = pd.read_csv(ROOT / PLACEMENT).set_index('home_id', verify_integrity=True)
    if set(placement.index) != {f'SYN-H{i:02}' for i in range(1,57)}:
        raise ValueError('Expected all 56 residential meter assignments')
    hours = minutes[::60].tz_convert(ZONE).tz_localize(None)
    powers, donors = {}, {}
    for donor in range(1,29):
        expected = station['residential_proxy']['donors'][str(donor)]
        path = hue_dir / expected['source_file']
        arr, evidence = proxy_for_donor(path, hours)
        homes = sorted(placement.index[placement['source_hue_home'] == donor])
        evidence['home_ids'] = homes
        if len(homes) != 2 or evidence != expected or arr.min() < 0:
            raise ValueError(f'Home mapping, source or coverage differs from HUE donor {donor} reference')
        for home in homes:
            powers[home] = arr
        donors[str(donor)] = evidence
    return powers, donors


def snapshot_checks(powers, minutes, services, station):
    """Validate all customer inputs against the two dated four-case power-flow records."""
    reference = {(r['case'], r['meter_id']): r for r in table(HERE / 'transformer-meter-results.csv')}
    cases = {'station_peak': 'station_kw', 'f2_peak': 'F2_kw'}
    results = {}
    for case, key in cases.items():
        row = station['coincident_peaks_kw']['one_minute_mixed_resolution'][key]
        position = minutes.get_loc(pd.Timestamp(row['utc']))
        totals = {}
        maximum_error = 0.
        for i, svc in enumerate(services):
            actual = float(powers[position, i])
            expected = float(reference[case, svc['meter_id']]['import_kw'])
            maximum_error = max(maximum_error, abs(actual - expected))
            feeder = svc['feeder_id']
            totals[feeder] = totals.get(feeder, 0.) + actual
        if maximum_error > 1e-6 or any(abs(totals[k] - row[k + '_kw']) > 2e-6 for k in totals):
            raise ValueError(f'{case}: historical customer inputs no longer match the design snapshot')
        results[case] = dict(utc=row['utc'], f1_customer_kw=totals['F1'], f2_customer_kw=totals['F2'],
                             checked_meters=len(services), maximum_meter_difference_kw=maximum_error)
    return results


def prepare(hue_dir, staging):
    services, _, _, _ = read_network()
    station = json.loads((HERE / 'West Hydro transformer sizing.json').read_text())
    clock = station['time_basis']
    minutes = pd.date_range(clock['first_utc_inclusive'], clock['end_utc_exclusive'], tz='UTC',
                            freq='min', inclusive='left')
    if len(minutes) != 1578240 or len(minutes) != clock['minute_rows']:
        raise ValueError('Incomplete three-year UTC calendar')
    if len(services) != 59 or sum(s['feeder_id'] == 'F1' for s in services) != 1:
        raise ValueError('Expected 59 billed services including one mill')
    sites = read_sites(minutes, station['facility_sources'])
    homes, donors = home_proxies(hue_dir, minutes, station)
    service_col = {s['customer_id']: i for i, s in enumerate(services)}
    if set(service_col) != set(homes) | set(SITES.values()):
        raise ValueError('Input customer IDs do not cover the 59 mapped services')
    home_cols = np.array([service_col[h] for h in homes])
    hourly = np.column_stack(list(homes.values()))
    binary = staging / 'LOADS.bin'
    with binary.open('wb') as f:
        for h in range(0, len(hourly), HOUR_BLOCK):
            end = min(h + HOUR_BLOCK, len(hourly))
            rows = slice(h * 60, end * 60)
            buf = np.empty(((end-h) * 60, 63), dtype='<f8')
            buf[:, home_cols] = np.repeat(hourly[h:end], 60, axis=0)
            for site, customer in SITES.items():
                buf[:, service_col[customer]] = sites[site][rows, 0]
            buf[:, 59:] = sites['public_ev'][rows, 1:]
            buf.tofile(f)
    if binary.stat().st_size != len(minutes)*63*8:
        raise ValueError('Minute power input size does not match the registered format')
    powers = np.memmap(binary, mode='r', dtype='<f8', shape=(len(minutes),63))
    snapshots = snapshot_checks(powers, minutes, services, station)
    local_year = minutes.tz_convert(ZONE).year.to_numpy()
    totals = {}
    for year in (2015, 2016, 2017):
        ix = np.flatnonzero(local_year == year)
        first, end = int(ix[0]), int(ix[-1]) + 1
        site_energy = {k + '_kwh': float(arr[first:end, 0].sum()/60) for k, arr in sites.items()}
        totals[str(year)] = dict(minutes=end-first, residential_kwh=float(hourly[first//60:end//60].sum()),
                                 **site_energy)
    boundary = next(i for i,s in enumerate(services) if s['customer_id'] == SITES['mill'])
    station_demand = powers[:, :59].sum(axis=1)
    f2_demand = station_demand - powers[:, boundary]
    for key, values in [('station_kw', station_demand), ('F2_kw', f2_demand)]:
        peak = station['coincident_peaks_kw']['one_minute_mixed_resolution'][key]
        pos = int(np.argmax(values))
        if minutes[pos] != pd.Timestamp(peak['utc']) or abs(values[pos]-peak[key]) > 2e-6:
            raise ValueError(f'Chronological customer peak differs from the station sizing case for {key}')
    metadata = dict(
        clock=clock,
        load_basis='Registered facility minute loads and 56 residential hourly HUE proxies.',
        household_equipment='No township-specific PV output, battery dispatch or private plug-in charging was superposed. '
                            'The HUE import proxy retains appliance or vehicle use already present in its donor.',
        residential_proxy=dict(basis=station['residential_proxy']['basis'],
                               clock_and_gaps=station['residential_proxy']['clock_and_gaps'],
                               target_home_hours_by_method=station['residential_proxy']['target_home_hours_by_method'],
                               donors=donors, placement_file=PLACEMENT, placement_sha256=sha256(ROOT / PLACEMENT)),
        facilities=station['facility_sources'],
        accounting='The mill total includes its river pumps. Grasshoppers is separate from the public EV lot. '
                   'The four public EV ports apportion its meter among phase pairs AB, BC, CA and AB.',
        intermediate=dict(file='LOADS.bin', dtype='float64, little-endian', layout='row-major, headerless',
                          sha256=sha256(binary), rows=len(minutes), columns=[s['meter_id'] for s in services] + PORTS,
                          units='kW', sign='positive when importing'),
        historical_snapshot_checks=snapshots, annual_customer_energy=totals)
    (staging / 'input-provenance.json').write_text(json.dumps(metadata, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hue-dir', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output_dir, prefix='preparing-') as tmp:
        stage = Path(tmp)
        prepare(args.hue_dir, stage)
        for file in ('LOADS.bin', 'input-provenance.json'):
            (stage / file).replace(args.output_dir / file)
    print(f'Prepared 1,578,240 minutes for all 59 registered meters and four public ports in {args.output_dir}.')


if __name__ == '__main__':
    main()
