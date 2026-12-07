"""Integrate the fixed Grasshoppers and public-lot meters to 15-minute kWh and verify both clocks."""
import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd


FACILITIES = Path(__file__).resolve().parents[1] / 'final_dataset' / 'facilities-fixed'
SITES = {'grasshoppers': ['station_kw'], 'public-ev': [f'port_{i}_kw' for i in range(1, 5)] + ['lot_kw']}
CLOCK = ['timestamp_utc', 'datetime_local']
YEAR_ROWS = {2015: 525600, 2016: 527040, 2017: 525600}
QUARTERS_PER_BLOCK = 2048


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def labels(start, stop, stride):
    utc = np.datetime64('2015-01-01T08:00:00', 's') + np.arange(start, stop, stride) * np.timedelta64(1, 'm')
    local = utc - np.timedelta64(8, 'h')
    return [np.char.add(np.datetime_as_string(utc, unit='s'), 'Z'),
            np.char.add(np.char.replace(np.datetime_as_string(local, unit='s'), 'T', ' '), '-08:00')]


def check_clock(frame, start, stop, stride):
    expected = labels(start, stop, stride)
    for name, values in zip(CLOCK, expected):
        require(np.array_equal(frame[name], values), f'{name}: unexpected timestamp at or after minute {start}')


def aggregate(source, stage, site, columns, validated_totals):
    source_file = source / f'{site}-minute.csv'
    destination = stage / f'{site}-quarter-hour-energy.csv'
    kwh_columns = [name.replace('_kw', '_kwh') for name in columns]
    quarter_blocks = []
    annual_minute_sums = {year: np.zeros(len(columns)) for year in YEAR_ROWS}
    bounds = np.cumsum([0, *YEAR_ROWS.values()])
    start = 0
    for chunk in pd.read_csv(source_file, usecols=CLOCK + columns, chunksize=15 * QUARTERS_PER_BLOCK):
        end = start + len(chunk)
        check_clock(chunk, start, end, 1)
        v = chunk[columns].to_numpy()
        require(len(v) % 15 == 0 and np.isfinite(v).all() and v.min() >= 0, f'{site}: invalid minute block')
        if site == 'public-ev':
            require(np.allclose(v[:, :-1].sum(axis=1), v[:, -1], rtol=0, atol=2.6e-9), 'Minute port sum')
        quarter = v.reshape(-1, 15, len(columns)).sum(axis=1) / 60.
        quarter_blocks.append(quarter)
        df = pd.DataFrame(quarter, columns=kwh_columns)
        for name in reversed(CLOCK):
            df.insert(0, name, chunk[name].to_numpy()[::15])
        df.to_csv(destination, mode='a', header=(start == 0), index=False, float_format='%.12f')
        for i, year in enumerate(YEAR_ROWS):
            lo, hi = max(start, bounds[i]), min(end, bounds[i + 1])
            if lo < hi:
                annual_minute_sums[year] += np.sum(v[lo - start:hi - start], axis=0) / 60.
        start = end
    require(start == bounds[-1], 'Incomplete source minute axis')
    result = pd.read_csv(destination)
    require(list(result.columns) == CLOCK + kwh_columns, 'Incorrect output columns')
    check_clock(result, 0, start, 15)
    values = result[kwh_columns].to_numpy()
    interval_error = float(np.max(np.abs(values - np.concatenate(quarter_blocks))))
    require(interval_error < 5.1e-13, 'Quarter-hour readback disagrees with minute integral')
    if site == 'public-ev':
        require(np.allclose(values[:, :-1].sum(axis=1), values[:, -1], rtol=0, atol=6.6e-10), 'Quarter-hour port sum')
    annual = {}
    for i, (year, minutes) in enumerate(YEAR_ROWS.items()):
        kwh = values[bounds[i] // 15:bounds[i + 1] // 15].sum(axis=0)
        require(np.allclose(kwh, annual_minute_sums[year], rtol=0, atol=1e-7), f'{site}: {year} annual integral')
        require(abs(kwh[-1] - validated_totals[year]) < 1e-6, f'{site}: {year} validated site total')
        annual[year] = dict(quarters=minutes // 15, energy_kwh=dict(zip(kwh_columns, kwh.tolist())))
    return dict(source=source_file.name, source_sha256=digest(source_file), file=destination.name,
                sha256=digest(destination), quarter_hours=len(result), max_interval_readback_error_kwh=interval_error,
                annual=annual)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', type=Path, default=FACILITIES)
    parser.add_argument('--output-dir', type=Path, default=FACILITIES)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    validation = args.source_dir / 'grasshoppers-public-ev-validation.json'
    reference = json.loads(validation.read_text())
    totals = {
        'grasshoppers': {int(y): v['fixed_kwh'] for y, v in reference['grasshoppers']['annual'].items()},
        'public-ev': {int(y): v['lot_kwh'] for y, v in reference['public_ev']['annual'].items()},
    }
    report = dict(timezone='UTC-08:00 fixed', interval='Left-closed 15-minute interval in kWh',
                  calculation='Sum the 15 published interval-mean kW readings divided by 60.',
                  minute_validation_sha256=digest(validation))
    with TemporaryDirectory(dir=args.output_dir, prefix='.quarter-') as folder:
        stage = Path(folder)
        for site, columns in SITES.items():
            report[site] = aggregate(args.source_dir, stage, site, columns, totals[site])
        (stage / 'grasshoppers-public-ev-quarter-hour-validation.json').write_text(json.dumps(report, indent=2) + '\n')
        for artifact in stage.iterdir():
            destination = args.output_dir / artifact.name
            if destination.exists():
                require(digest(artifact) == digest(destination), f'{destination} differs from new output')
        for artifact in stage.iterdir():
            if not (args.output_dir / artifact.name).exists():
                artifact.replace(args.output_dir / artifact.name)


if __name__ == '__main__':
    main()
