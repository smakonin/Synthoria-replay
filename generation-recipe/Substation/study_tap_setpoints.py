"""Replay the fixed-clock DS21 scenario at four tap-controller setpoints on its 120 V base.

Build LOADS.bin with prepare_fixed_minute_inputs.py, prepare NETWORK.txt and ratings.txt
with prepare_minute_network.py --rating-spec, and compile minute_power_flow.cpp with
a C++17 compiler. Pass those inputs with --work-dir and --engine. The study starts
each run at the neutral tap. Among tested setpoints that meet every service voltage
limit and continuous equipment rating, select the one with the fewest tap movements.
Break ties by choosing the setpoint closest to the historical 123 V target.
"""
import argparse
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from package_minute_simulation import HERE, N, NORMAL, mapped, read_csv, sha, write_rows


SETPOINTS = (123.0, 122.75, 122.5, 122.25)
HALF_BAND = 0.75
BASELINE = SETPOINTS[0]


def network_with_setpoint(network, target):
    lines = network.read_text().splitlines()
    control = lines[1].split()
    if float(control[1]) != 0.625 or float(control[3]) != HALF_BAND or control[4:6] != ['-16', '16']:
        raise ValueError('Expected 0.625% tap steps, a 0.75 V half-band and ±16 travel limits')
    control[2] = str(target)
    lines[1] = ' '.join(control)
    return '\n'.join(lines) + '\n'


def summarize(directory, target, load_digest):
    services = read_csv(HERE/'F1 service connections.csv') + read_csv(HERE/'F2 service connections.csv')
    bounds = np.array([NORMAL[int(s['secondary_voltage_ll_v'])] for s in services])
    h01 = [s['meter_id'] for s in services].index('SYN-M01')
    homes = [i for i,s in enumerate(services) if s['customer_id'].startswith('SYN-H')]
    if len(services) != 59 or len(homes) != 56:
        raise ValueError('Incorrect meter roster')
    volts = mapped(directory/'VOLTAGES.bin', (N,len(services),4))
    minima = np.full((len(services),2), np.inf)
    maxima = np.full((len(services),2), -np.inf)
    low_count = high_count = bad_count = distinct_minutes = 0
    for start in range(0, N, 8192):
        block = volts[start:start+8192]
        if not np.isfinite(block).all() or (block[:,:,::2]>block[:,:,1::2]).any():
            raise ValueError('Invalid voltage extrema')
        low = (block[:,:,::2] < bounds[:,::2]).any(axis=2)
        high = (block[:,:,1::2] > bounds[:,1::2]).any(axis=2)
        bad = low | high
        low_count += int(low.sum())
        high_count += int(high.sum())
        bad_count += int(bad.sum())
        distinct_minutes += int(bad.any(axis=1).sum())
        minima = np.minimum(minima, block[:,:,::2].min(axis=0))
        maxima = np.maximum(maxima, block[:,:,1::2].max(axis=0))

    fields = (HERE/'minute-engine-columns.txt').read_text().split()
    series = mapped(directory/'SERIES.bin',(N,len(fields)))
    power = series[:,fields.index('station_source_kw')]
    taps = series[:,fields.index('tap_position')]
    bus = series[:,fields.index('bus_120v_base')]
    steps = (bus < target-HALF_BAND).astype(int) - (bus > target+HALF_BAND).astype(int)
    commands = np.clip(taps+steps, -16, 16)-taps
    if taps[0] != 0 or not np.array_equal(np.diff(taps),commands[:-1]):
        raise ValueError(f'Tap sequence does not follow the {target} V target')
    losses_kwh = sum(np.sum(series[:,i])/60 for i,f in enumerate(fields) if f.endswith('_loss_kw'))
    assets = read_csv(directory/'rating-results.csv')
    if len(assets) != 262 or len({a['asset_id'] for a in assets}) != 262:
        raise ValueError('Incomplete equipment results')

    return dict(setpoint_v=target, half_band_v=HALF_BAND, low_band_v=target-HALF_BAND,
                high_band_v=target+HALF_BAND, minutes=N, meter_minutes_checked=N*len(services),
                high_meter_minutes=high_count, low_meter_minutes=low_count,
                outside_normal_meter_minutes=bad_count, distinct_outside_minutes=distinct_minutes,
                h01_ln_min_v=minima[h01,0], h01_ln_max_v=maxima[h01,0],
                h01_ll_min_v=minima[h01,1], h01_ll_max_v=maxima[h01,1],
                lowest_home_leg_v=min(minima[homes,0]), highest_home_leg_v=max(maxima[homes,0]),
                lowest_home_line_pair_v=min(minima[homes,1]), highest_home_line_pair_v=max(maxima[homes,1]),
                tap_operations=np.count_nonzero(np.diff(taps)), tap_min=int(taps.min()), tap_max=int(taps.max()),
                tap_final=int(taps[-1]), source_peak_kw=float(power.max()), source_energy_kwh=power.sum()/60,
                network_loss_kwh=losses_kwh, assets_over_rating=sum(int(a['minutes_above_nameplate'])>0 for a in assets),
                highest_equipment_loading_pct=max(float(a['peak_loading_pct']) for a in assets),
                network_config_sha256=sha(directory/'NETWORK.txt'), input_load_sha256=load_digest)


def write_comparison(destination, records):
    for row in records:
        row['selected'] = False
    acceptable = [r for r in records if not r['outside_normal_meter_minutes'] and not r['assets_over_rating']]
    if acceptable:
        selected = min(acceptable, key=lambda r: (r['tap_operations'], abs(r['setpoint_v'] - BASELINE)))
        selected['selected'] = True
    write_rows(destination, records)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--work-dir', type=Path, required=True,
                   help='Prepared DS21 engine inputs (NETWORK.txt, LOADS.bin and ratings.txt)')
    p.add_argument('--engine', type=Path, required=True, help='Compiled Substation/minute_power_flow.cpp')
    p.add_argument('--output', type=Path, required=True, help='Destination comparison CSV')
    p.add_argument('--scratch-dir', type=Path, help='Existing temporary filesystem with 4 GB free')
    args = p.parse_args()
    w = args.work_dir.resolve()
    digest = sha(w/'LOADS.bin')
    records = []
    for target in SETPOINTS:
        with TemporaryDirectory(dir=args.scratch_dir) as temp:
            d = Path(temp)
            (d/'NETWORK.txt').write_text(network_with_setpoint(w/'NETWORK.txt', target))
            subprocess.run([args.engine.resolve(), d/'NETWORK.txt', w/'LOADS.bin', d/'SERIES.bin',
                            d/'VOLTAGES.bin', '0', w/'ratings.txt', d/'rating-results.csv'], check=True)
            records.append(summarize(d, target, digest))
    write_comparison(args.output,records)


if __name__ == '__main__':
    main()
