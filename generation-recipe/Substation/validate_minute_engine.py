"""Replay four established Python operating points in the compiled minute engine."""
import argparse
import csv
from datetime import datetime
import json
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory

from prepare_minute_network import HERE, write_config


def read_rows(name):
    with (HERE / name).open(newline='') as stream:
        return list(csv.DictReader(stream))


def compare(engine, minute_inputs):
    study = json.loads((HERE / 'transformer-flow-summary.json').read_text())
    meters = read_rows('transformer-meter-results.csv')
    service_order = [r['meter_id'] for r in
                     read_rows('F1 service connections.csv') + read_rows('F2 service connections.csv')]
    start = datetime.fromisoformat('2015-01-01T08:00:00+00:00')
    columns = (HERE / 'minute-engine-columns.txt').read_text().splitlines()
    meter_fields = ('meter_ln_min_v', 'meter_ln_max_v', 'meter_ll_min_v', 'meter_ll_max_v')
    worst_voltage = 0.
    worst_power = 0.
    with TemporaryDirectory() as tmp, minute_inputs.open('rb') as all_inputs:
        scratch = Path(tmp)
        config = scratch / 'network.txt'
        write_config(config)
        for case, prior in study['cases'].items():
            reference = {r['meter_id']:r for r in meters if r['case']==case}
            ordered = [reference[meter] for meter in service_order]
            if case in study['source_timestamps_utc']:
                stamp = datetime.fromisoformat(study['source_timestamps_utc'][case])
                idx = int((stamp-start).total_seconds() / 60)
                all_inputs.seek((idx*(len(ordered)+4) + len(ordered))*8)
                ports = struct.unpack('<4d', all_inputs.read(32))
            else:
                ports = [6.6]*4 if case=='import' else [0.]*4
            power = [float(r['import_kw']) for r in ordered]
            (scratch/'load.bin').write_bytes(struct.pack(f'<{len(power)+4}d', *power, *ports))
            subprocess.run([str(engine.resolve()), config, scratch/'load.bin', scratch/'series.bin',
                            scratch/'volt.bin', str(prior['station_tap_position'])], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            expected_v = [float(r[field]) for r in ordered for field in meter_fields]
            actual_v = struct.unpack(f'<{len(expected_v)}d', (scratch/'volt.bin').read_bytes())
            worst_voltage = max(worst_voltage, max(abs(a-b) for a,b in zip(expected_v, actual_v)))
            actual = dict(zip(columns, struct.unpack(f'<{len(columns)}d', (scratch/'series.bin').read_bytes())))
            expected = dict(station_source_kw=prior['source_kw'], station_source_kvar=prior['source_kvar'],
                            station_core_loss_kw=prior['station_core_loss_kw'],
                            station_winding_loss_kw=prior['station_load_loss_kw'])
            for feeder, f in prior['feeders'].items():
                prefix = feeder.lower()
                expected.update({f'{prefix}_customer_kw': f['net_customer_kw'],
                                 f'{prefix}_conductor_loss_kw': f['line_loss_kw'],
                                 f'{prefix}_service_core_loss_kw': f['service_core_loss_kw'],
                                 f'{prefix}_service_winding_loss_kw': f['service_load_loss_kw']})
            worst_power = max(worst_power, max(abs(actual[k]-v) for k,v in expected.items()))
            if actual['tap_next_change'] or actual['tap_position']!=prior['station_tap_position']:
                raise ValueError(f'{case}: steady control tap differs')
    if worst_voltage>2e-5 or worst_power>1.5e-5:
        raise ValueError(f'Prior operating points disagree by {worst_voltage} V, {worst_power} kW/kvar')
    print(f'Four snapshots and 59 meters: max |ΔV| {worst_voltage:.9f} V, '
          f'max |ΔP,Q| {worst_power:.9f} kW/kvar')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('engine', type=Path)
    parser.add_argument('minute_inputs', type=Path)
    args = parser.parse_args()
    compare(args.engine, args.minute_inputs)
