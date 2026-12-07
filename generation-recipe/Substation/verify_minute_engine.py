"""Compare chronological network results to the established Python power flow."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from size_feeder_conductors import HERE, NORMAL_RANGE, primary_assignment, read_network, table
from study_transformer_losses import STATION, registered_lines
from transformer_power_flow import TransformerNetwork


def check(work_dir, reference_exceptions=None):
    services, segments, volts, _ = read_network()
    ratings = {r['transformer_id']: r for r in table(HERE / 'service-transformer-ratings.csv')}
    params = {r['transformer_id']: r for r in table(HERE / 'transformer-electrical-parameters.csv')}
    network = TransformerNetwork(services, segments, primary_assignment(ratings), volts, params, STATION)
    impedance, ampacity = registered_lines(segments)
    pf = np.array([float(ratings[s['transformer_id']]['import_power_factor']) for s in services])
    fields = (HERE / 'minute-engine-columns.txt').read_text().split()
    n = 1578240
    meters = len(services)
    series = np.memmap(work_dir / 'SERIES.bin', dtype='<f8', mode='r').reshape(n, len(fields))
    voltages = np.memmap(work_dir / 'VOLTAGES.bin', dtype='<f8', mode='r').reshape(n, meters, 4)
    loads = np.memmap(work_dir / 'LOADS.bin', dtype='<f8', mode='r').reshape(n, meters + 4)

    def column(name):
        return series[:, fields.index(name)]

    control = json.loads((HERE / 'transformer-flow-summary.json').read_text())['voltage_control']
    taps = column('tap_position')
    sensed = column('bus_120v_base')
    delta = np.where(sensed < control['setpoint_v_on_120_base'] - control['half_band_v'], 1,
                     np.where(sensed > control['setpoint_v_on_120_base'] + control['half_band_v'], -1, 0))
    expected = np.clip(taps + delta, control['minimum_tap'], control['maximum_tap'])
    if taps[0] != 0 or not np.array_equal(taps[1:], expected[:-1]):
        raise ValueError('Tap chronology differs from the delayed control decision')
    if not np.array_equal(column('tap_next_change'), expected - taps):
        raise ValueError('Logged tap commands differ from the physical control decision')
    if not np.array_equal(column('tap_change'), np.diff(taps, prepend=taps[0])):
        raise ValueError('Logged tap movements differ from actual tap positions')

    start = datetime.fromisoformat('2015-01-01T08:00:00+00:00')
    scenarios = json.loads((HERE / 'transformer-flow-summary.json').read_text())
    times = list(scenarios['source_timestamps_utc'].values()) + [
        '2016-02-29T20:00:00+00:00', '2016-03-13T10:00:00+00:00', '2016-11-06T09:00:00+00:00',
        '2016-01-01T08:00:00+00:00', '2017-01-01T08:00:00+00:00']
    samples = {int((datetime.fromisoformat(t) - start).total_seconds() / 60) for t in times}
    samples.update(np.linspace(0, n - 1, 32, dtype=int).tolist())
    for signal in ('f1_head_kw', 'f2_head_kw', 'station_source_kw', 'bus_120v_base'):
        samples.update([int(column(signal).argmin()), int(column(signal).argmax())])
    h01 = next(i for i, r in enumerate(services) if r['customer_id'] == 'SYN-H01')
    for k in range(4):
        samples.add(int((np.argmin if k % 2 == 0 else np.argmax)(voltages[:, h01, k])))
    reference_minutes = set()
    if reference_exceptions is not None:
        for row in table(reference_exceptions):
            elapsed = (datetime.fromisoformat(row['timestamp_utc']) - start).total_seconds()
            if elapsed % 60 or not 0 <= elapsed < 60*n:
                raise ValueError(f"Invalid reference exception time {row['timestamp_utc']}")
            reference_minutes.add(int(elapsed // 60))
        for t in reference_minutes:
            samples.update(range(max(0,t-1), min(n,t+2)))
    movements = np.flatnonzero(np.diff(taps)) + 1
    if len(movements):
        for m in movements[np.linspace(0, len(movements) - 1, min(16, len(movements)), dtype=int)]:
            samples.update([int(m - 1), int(m)])
    peaks = {}
    exception_minutes = set()
    rating_file = work_dir / 'rating-results.csv'
    if rating_file.exists():
        rows = table(rating_file)
        if len(rows) != len(segments) + len(ratings) + 1:
            raise ValueError('Incomplete peak equipment loading record')
        for row in rows:
            t = int(row['peak_minute'])
            samples.add(t)
            peaks.setdefault(t, []).append(row)
        # Evaluate active export as well as import, including individual extrema
        # and the minute of maximum coincident residential net export.
        homes = np.array([s['customer_id'].startswith('SYN-H') for s in services])
        bounds = np.array([NORMAL_RANGE[int(s['secondary_voltage_ll_v'])] for s in services])
        smallest = float('inf')
        for start_row in range(0,n,8192):
            net = loads[start_row:start_row+8192,:meters][:,homes].sum(axis=1)
            v = voltages[start_row:start_row+8192]
            outside = ((v[:,:,::2] < bounds[:,::2]) | (v[:,:,1::2] > bounds[:,1::2])).any(axis=(1,2))
            exception_minutes.update((start_row + np.flatnonzero(outside)).tolist())
            j = int(np.argmin(net))
            if net[j] < smallest:
                smallest, most_export = net[j], start_row+j
        samples.add(most_export)
        for t in exception_minutes:
            samples.update(range(max(0,t-1), min(n,t+2)))
        for i in np.where(homes)[0]:
            samples.add(int(loads[:,i].argmin()))

    errors = {'meter_voltage_v': 0., 'bus_ln_v': 0., 'source_power_kw_or_kvar': 0.,
              'feeder_power_kw': 0., 'loss_component_kw': 0.}
    line_indices = {r['id']:i for i,r in enumerate(segments)}
    if peaks:
        errors['asset_peak_loading_pct'] = 0.

    def compare(group, a, b):
        error = float(np.max(np.abs(np.asarray(a) - np.asarray(b))))
        if not np.isfinite(error):
            raise ValueError(f'Nonfinite result in {group}')
        errors[group] = max(errors[group], error)

    for t in sorted(samples):
        f = network.solve(impedance, loads[t, :meters], pf, loads[t, meters:],
                          taps[t] * control['step_pct'])
        compare('meter_voltage_v', f['values'], voltages[t])
        compare('bus_ln_v', abs(f['bus'][:3]), [column('bus_ln_' + p + '_v')[t] for p in 'abc'])
        compare('source_power_kw_or_kvar', [f['source_kva'].real, f['source_kva'].imag],
                [column('station_source_kw')[t], column('station_source_kvar')[t]])
        compare('loss_component_kw', [f['station_series'].real, f['station_core'].real],
                [column('station_winding_loss_kw')[t], column('station_core_loss_kw')[t]])
        for row in peaks.get(t, []):
            ident = row['asset_id']
            if ident in line_indices:
                i = line_indices[ident]
                pct = 100 * np.max(f['currents'][i] / ampacity[i])
            elif ident == STATION:
                pct = f['station_loading']
            else:
                pct = f['service_loading'][network.tx_ids.index(ident)]
            compare('asset_peak_loading_pct', pct, float(row['peak_loading_pct']))
        for feeder in ('F1', 'F2'):
            name = feeder.lower()
            line = [s['feeder_id'] == feeder for s in segments]
            tx = [ratings[i]['feeder_id'] == feeder for i in network.tx_ids]
            members = [s['feeder_id'] == feeder for s in services]
            losses = [f['line_loss'][line].sum(), f['service_core'][tx].real.sum(),
                      f['service_series'][tx].real.sum()]
            compare('loss_component_kw', losses, [column(name + '_' + k + '_loss_kw')[t]
                    for k in ('conductor','service_core','service_winding')])
            compare('feeder_power_kw', loads[t, :meters][members].sum() + sum(losses), column(name + '_head_kw')[t])

    if not all(np.isfinite(v) and v < .0001 for v in errors.values()):
        raise ValueError(f'Chronological and reference power flows differ: {errors}')
    return {'reference': 'transformer_power_flow.py with the chronological tap and same signed meter/port loads',
            'tap_transitions_checked': n - 1, 'sample_minutes': len(samples), 'meters_per_sample': meters,
            'selection': 'Uniform dates, prior case timestamps, calendar boundaries, civil clock transition dates, leap day, source and feeder extremes, H01 extremes and selected tap transitions.'
                         + (' Includes peaks for every conductor and transformer, each home’s minimum signed power, minimum combined residential demand and every out-of-range service minute together with its adjacent minutes.' if peaks else ''),
            'distinct_voltage_exception_minutes_checked': len(exception_minutes) if peaks else None,
            'reference_exception_minutes_checked': len(reference_minutes),
            'max_absolute_difference': errors,
            'utc_samples': [datetime.fromtimestamp(start.timestamp() + t*60, timezone.utc).isoformat()
                            for t in sorted(samples)]}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work-dir', type=Path, required=True)
    parser.add_argument('--reference-exceptions', type=Path,
                        help='Include these previous exception times and neighbouring minutes in the independent solve')
    args = parser.parse_args()
    directory = args.work_dir
    result = check(directory, args.reference_exceptions)
    (directory / 'independent-validation.json').write_text(json.dumps(result, indent=2) + '\n')
    print('Reference power flow agrees at', result['sample_minutes'], 'minutes.',
          result['max_absolute_difference'], flush=True)
