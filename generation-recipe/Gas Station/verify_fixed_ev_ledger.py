"""Rebuild public-lot minute channels from the released ledger and compare a second run."""
import argparse
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
FIXED = timezone(timedelta(hours=-8))
START = datetime(2015, 1, 1, tzinfo=FIXED)
MINUTES = (datetime(2018, 1, 1, tzinfo=FIXED) - START) // timedelta(minutes=1)
FILES = ('grasshoppers-minute.csv', 'public-ev-minute.csv', 'public-ev-sessions.csv')
PORTS = [f'port_{n}_kw' for n in range(1, 5)]


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def minute_index(value):
    instant = datetime.fromisoformat(value.replace('Z', '+00:00'))
    delta = instant - START
    i, remainder = divmod(delta, timedelta(minutes=1))
    require(instant.utcoffset() == timedelta(0) and not remainder, 'Expected a UTC minute boundary')
    return i


def check_ledger(directory):
    powers = np.zeros((MINUTES, 4))
    parked = np.zeros((MINUTES, 4), dtype=bool)
    worker_kw = np.zeros(MINUTES)
    worker_present = np.zeros(MINUTES, dtype=bool)
    seen = set()
    workers = 0
    with (directory / FILES[2]).open(newline='') as stream:
        for row in csv.DictReader(stream):
            visit = row['visit_id']
            require(visit not in seen, f'{visit}: duplicate visit')
            seen.add(visit)
            port = int(row['port']) - 1
            a, b, c = [minute_index(row[k]) for k in ('timestamp_utc', 'charging_end_utc', 'parking_end_utc')]
            rate = float(row['power_kw'])
            require(0 <= a < b <= c <= MINUTES and 0 <= port < 4 and 0 < rate <= 6.6, visit)
            require(not parked[a:c, port].any(), f'{visit}: double-booked stall')
            require(b - a == int(row['charge_minutes']) and c - a == int(row['park_minutes']), visit)
            require(abs((b - a) * rate / 60 - float(row['energy_kwh'])) < 1e-10, visit)
            require(row['datetime_local'] == (START + timedelta(minutes=a)).isoformat(sep=' '), visit)
            parked[a:c, port] = True
            powers[a:b, port] = rate
            if row['cohort'] == 'external_worker':
                require(a % 1440 == 390 and c - a == 480 and not worker_present[a:c].any(), visit)
                workers += 1
                worker_kw[a:b] = rate
                worker_present[a:c] = True
            else:
                require(row['cohort'] == 'public', f'{visit}: unknown cohort')

    start = 0
    max_kw_error = 0.
    for chunk in pd.read_csv(directory / FILES[1], chunksize=65536):
        end = start + len(chunk)
        expected_times = pd.date_range(START + timedelta(minutes=start), periods=len(chunk), freq='min')
        require(np.array_equal(chunk['timestamp_utc'], expected_times.tz_convert('UTC').strftime('%Y-%m-%dT%H:%M:%SZ')),
                f'UTC timestamps at row {start}')
        fixed_labels = expected_times.strftime('%Y-%m-%d %H:%M:%S-08:00')
        require(np.array_equal(chunk['datetime_local'], fixed_labels), f'Fixed local timestamps at row {start}')
        block = powers[start:end]
        observed = chunk[[*PORTS, 'lot_kw', 'external_worker_kw']].to_numpy()
        expected = np.column_stack((block, block.sum(axis=1), worker_kw[start:end]))
        error = np.max(np.abs(expected - observed))
        require(error < 5.1e-10, f'Minute power differs at row {start}')
        max_kw_error = max(max_kw_error, float(error))
        counts = np.column_stack((parked[start:end].sum(axis=1), (block > 0).sum(axis=1), worker_present[start:end]))
        require(np.array_equal(chunk[['occupied_stalls', 'active_ports', 'external_worker_stalls']], counts),
                f'Stall or port occupancy differs at row {start}')
        start = end
    require(start == MINUTES, 'Incomplete minute axis')
    return dict(minutes=start, visits=len(seen), external_worker_visits=workers,
                occupied_stall_minutes=int(parked.sum()), active_port_minutes=int(np.count_nonzero(powers)),
                worker_energy_kwh=float(worker_kw.sum() / 60), max_reconstructed_power_error_kw=max_kw_error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release-dir', type=Path, default=ROOT / 'final_dataset' / 'facilities-fixed')
    parser.add_argument('--replay-dir', type=Path, help='Optional second run of align_fixed_facilities.py')
    args = parser.parse_args()
    result = check_ledger(args.release_dir)
    result['release_sha256'] = {name: digest(args.release_dir / name) for name in FILES}
    if args.replay_dir:
        require(args.replay_dir.resolve() != args.release_dir.resolve(), 'Use a separate replay directory')
        for name in FILES:
            require(digest(args.replay_dir / name) == result['release_sha256'][name], f'{name}: replay differs')
        result['deterministic_replay'] = 'All three CSV files matched byte for byte across two runs.'
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
