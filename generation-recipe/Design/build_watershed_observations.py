"""Publish pinned GeoMet daily observations for the fixed-local-date water-use join.

Use --output-dir and --flat-output for a replay without changing the issued files.
GeoMet LOCAL_DATE remains an observation-date label, not a UTC observation instant.
"""
import argparse
import csv
from decimal import Decimal
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from castlegar_geomet import read_daily
from normalize_supporting_csvs import normalize_file

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT/'final_dataset/cedar-creek-watershed'
NAME = 'watershed-observations-daily.csv'
RELATIVE_NAME = 'cedar-creek-watershed/'+NAME
# Working field, GeoMet property, flat-release field, published decimal places.
FIELDS = (
    ('rain_mm', 'TOTAL_RAIN', 'RAINFALL', 1),
    ('snowfall_cm', 'TOTAL_SNOW', 'SNOWFALL', 1),
    ('total_precip_mm', 'TOTAL_PRECIPITATION', 'TOTAL_PRECIPITATION', 1),
    ('snow_on_ground_cm', 'SNOW_ON_GROUND', 'SNOW_DEPTH', 0),
    ('mean_temp_c', 'MEAN_TEMPERATURE', 'MEAN_TEMPERATURE', 1),
    ('min_temp_c', 'MIN_TEMPERATURE', 'MINIMUM_TEMPERATURE', 1),
    ('max_temp_c', 'MAX_TEMPERATURE', 'MAXIMUM_TEMPERATURE', 1),
)
WATER_FIELDS = {'rain_mm', 'snowfall_cm', 'total_precip_mm', 'snow_on_ground_cm'}


def number(value, places):
    if value is None:
        return ''
    value = Decimal(str(value))
    if not value.is_finite():
        raise ValueError('GeoMet daily measurement must be finite or null')
    return format(value, f'.{places}f')


def observations(snapshot=None):
    source = read_daily() if snapshot is None else read_daily(snapshot=snapshot)
    if len(source) != 1096:
        raise ValueError('Expected all 1096 GeoMet daily records')
    rows = []
    for i, row in enumerate(source):
        day = str(date(2015, 1, 1)+timedelta(days=i))
        if (row['LOCAL_DATE'] != day+' 00:00:00'
                or str(row['CLIMATE_IDENTIFIER']) != '1141455'
                or row['STN_ID'] != 1105 or row['STATION_NAME'] != 'CASTLEGAR A'):
            raise ValueError('Unexpected GeoMet daily station or date near '+day)
        result = dict(observation_date=day, observation_interval='daily',
                      station_name='CASTLEGAR A', precip_climate_id='1141455',
                      snow_depth_climate_id='1141455', temperature_climate_id='1141455')
        count = 0
        for name, key, _, places in FIELDS:
            value = number(row[key], places)
            code = row[key+'_FLAG']
            code = '' if code is None else code
            if not isinstance(code, str):
                raise ValueError('Unexpected GeoMet daily flag for '+key)
            result[name], result[name+'_flag'] = value, code
            if name in WATER_FIELDS:
                result[name+'_trace'] = int(code == 'T')
                result[name+'_missing'] = int(not value and code != 'T')
            count += bool(value or code == 'T')
        result.update(reported_measurements=count,
                      observation_status='complete' if count == 7 else 'partial' if count else 'missing')
        rows.append(result)
    return rows


def write_csv(path, rows, *, working=False):
    """Replace one destination atomically without modifying linked copies."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', newline='', dir=path.parent,
                                prefix='.'+path.name+'.', suffix='.partial', delete=False) as stream:
            temporary = Path(stream.name)
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator='\r\n')
            writer.writeheader()
            writer.writerows(rows)
        if working:
            normalize_file(temporary, RELATIVE_NAME)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    return {'path': str(path.resolve()), 'rows': len(rows), 'sha256': digest}


def build(output_dir=OUT, *, flat_output=None, snapshot=None):
    output = Path(output_dir)/NAME
    if flat_output is not None and Path(flat_output).resolve() == output.resolve():
        raise ValueError('Working and flat CSV destinations must differ')
    rows = observations(snapshot)
    report = {'source': 'Pinned ECCC GeoMet climate-daily observations',
              'working': write_csv(output, rows, working=True)}
    if flat_output is not None:
        flat = []
        for row in rows:
            result = {'LOCAL_DATE': row['observation_date']}
            for name, _, key, _ in FIELDS:
                result[key], result[key+'_FLAG'] = row[name], row[name+'_flag']
            result['REPORTED_MEASUREMENTS'] = row['reported_measurements']
            result['OBSERVATION_STATUS'] = row['observation_status']
            flat.append(result)
        report['flat'] = write_csv(flat_output, flat)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=OUT,
                        help='Working daily CSV directory; defaults to the working release')
    parser.add_argument('--flat-output', type=Path,
                        help='Also write the matching flat watershed-weather.csv to this path')
    parser.add_argument('--snapshot', type=Path,
                        help='Alternative path to the identical pinned GeoMet source snapshot')
    args = parser.parse_args()
    print(json.dumps(build(args.output_dir, flat_output=args.flat_output,
                           snapshot=args.snapshot), indent=2))


if __name__=='__main__':
    main()
