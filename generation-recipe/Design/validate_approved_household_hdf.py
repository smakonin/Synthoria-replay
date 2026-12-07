"""Compare every applicable household series through NILMTK with the deposit CSVs."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import warnings

import numpy as np
import pandas as pd
from nilmtk import DataSet

MINUTES = 1_578_240
FIRST_UTC = 1420099200
CLOCK = ['TIMESTAMP_UTC', 'LOCAL_DATE', 'LOCAL_TIME']


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def energy_cents(values):
    """Convert kWh to hundredths of Wh using decimal half-even at rounding boundaries."""
    scaled = values * 100000
    rounded = np.rint(scaled).astype(np.int64)
    near_half = np.abs(np.abs(scaled - rounded) - .5) <= 2 * np.spacing(np.maximum(abs(scaled), 1))
    if near_half.any():
        unique, inverse = np.unique(values[near_half], return_inverse=True)
        exact = [int(round(Decimal(str(float(v))) * 100000)) for v in unique]
        rounded[near_half] = np.asarray(exact)[inverse]
    return rounded


def check_home(task):
    home, archive, source = task
    with (source/'electricity-channels.csv').open() as f:
        mapping = {r['CHANNEL_NAME'].upper(): int(r['METER_NUMBER']) for r in csv.DictReader(f)}
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', message="Building .* has an empty 'appliances' list.")
        ds = DataSet(str(archive))
    result = dict(home=f'SYN-H{home:02}', source_sha256={})
    try:
        for quantity, offset, step in [('power', 7, 1), ('energy', 63, 15)]:
            path = source/f'house{home:02}-{quantity}.csv'
            result['source_sha256'][path.name] = digest(path)
            headers = list(pd.read_csv(path, nrows=0))
            channels = headers[3:]
            assert headers[:3] == CLOCK and len(set(channels)) == len(channels)
            if quantity == 'power':
                result['channels'] = channels
            else:
                assert channels == result['channels']
            frame = pd.read_csv(path, usecols=['TIMESTAMP_UTC', *channels], float_precision='round_trip')
            stamps = frame.pop('TIMESTAMP_UTC').to_numpy()
            assert np.array_equal(stamps, FIRST_UTC + np.arange(0, MINUTES, step) * 60)
            index = pd.to_datetime(stamps, utc=True, unit='s')
            for channel in channels:
                meter = ds.buildings[offset+home].elec[mapping[channel]]
                suffix = '_W' if quantity == 'power' else '_kWh'
                assert meter.metadata['name'] == channel.lower() + suffix
                position = 0
                for block in meter.load(physical_quantity=quantity, ac_type='active', chunksize=2_000_000):
                    end = position + len(block)
                    assert block.index.equals(index[position:end])
                    values = block[quantity, 'active'].to_numpy()
                    expected = frame[channel].to_numpy()[position:end]
                    assert np.isfinite(values).all()
                    if quantity == 'energy':
                        values = energy_cents(values)
                        expected = np.rint(expected * 100).astype(np.int64)
                    if not np.array_equal(values, expected):
                        j = int(np.flatnonzero(values != expected)[0])
                        raise ValueError(f'{path.name} {channel} {index[position+j]}: {values[j]} vs {expected[j]}')
                    position = end
                assert position == len(index)
    finally:
        ds.store.close()
    print(f'House {home:02} verified', flush=True)
    return result


def validate(archive, source, workers):
    with ProcessPoolExecutor(max_workers=workers) as pool:
        homes = list(pool.map(check_home, [(i, archive, source) for i in range(1,57)]))
    channels = sum(len(h['channels']) for h in homes)
    return dict(homes=len(homes), buildings=112, applicable_channels=channels,
                logical_meter_series=2*channels, sample_values_checked=channels*(MINUTES+MINUTES//15),
                power_samples_checked=channels*MINUTES, energy_samples_checked=channels*(MINUTES//15),
                minutes_per_home=MINUTES, quarter_hours_per_home=MINUTES//15,
                input_files_checked=112, method='NILMTK ElecMeter.load. Every UTC timestamp and applicable channel compared with approved CSVs. Minute-start W compared exactly. Original quarter-hour kWh compared in Wh at two decimals, with decimal half-even rounding.', per_home=homes)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workers', type=int, default=3)
    args = parser.parse_args()
    report = validate(args.archive, args.source, args.workers)
    args.output.write_text(json.dumps(report, indent=2)+'\n')
