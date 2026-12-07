"""Read the pinned Castlegar GeoMet responses without downloading or copying them.

Provider nulls and property names are retained by read_daily/read_hourly.  The
hourly compatibility adapter keeps the existing preparation CSV column names;
those names are not a claim that the Historical Climate Data CSV was consumed.
"""
from datetime import datetime, timedelta
from pathlib import Path
import hashlib
import json
import zipfile


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = PROJECT_ROOT / 'Article/todo-evidence/TD08/geomet-castlegar-source-snapshot.zip'
SNAPSHOT_SHA256 = '257c648be2c6dc264a01c08aa53f73bdcadcb5ed287a420cbf2805f57c59e1c5'
RESPONSES = {
    'daily-1141455': ('daily-1141455.json',
        '27291980b62a7166a8cbe7d24f84c0dcdbe9189a492512f90df9d117d6ed8e86', 1096),
    'hourly-1141460-2015-local-year': ('hourly-1141460-2015-local-year.json',
        '43cf6f65261b649808ecc4447c0d9ef943e2b07909d70bc745fa6385542d968a', 8721),
    'hourly-1141460-2016-local-year': ('hourly-1141460-2016-local-year.json',
        '166dbd20bc0554dc6920bbfc56827466e370a45bb1ed8acbf3a4a27ee898c18b', 8781),
    'hourly-1141460-2017-local-year': ('hourly-1141460-2017-local-year.json',
        '88ffad23edf76207f5feeb5da4fc0062f7974048bbb9df0b18d799a518dad0bd', 8757),
}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _read(snapshot=SNAPSHOT):
    path = Path(snapshot)
    _require(hashlib.sha256(path.read_bytes()).hexdigest() == SNAPSHOT_SHA256,
             f'Unrecognised Castlegar GeoMet snapshot: {path}')
    responses = {}
    with zipfile.ZipFile(path) as archive:
        acquisition = json.loads(archive.read('comparison-acquisition.json'))
        for key, (filename, expected_sha, count) in RESPONSES.items():
            payload = archive.read(filename)
            _require(hashlib.sha256(payload).hexdigest() == expected_sha,
                     f'GeoMet response checksum failed: {filename}')
            evidence = acquisition[key]
            _require(evidence['file'] == filename and evidence['sha256'] == expected_sha
                     and evidence['features'] == count,
                     f'GeoMet acquisition receipt mismatch: {filename}')
            _require(evidence['request_url'].startswith(
                'https://api.weather.gc.ca/collections/climate-'),
                f'Unexpected GeoMet acquisition URL: {filename}')
            response = json.loads(payload)
            features = response['features']
            _require(response['type'] == 'FeatureCollection'
                     and len(features) == count
                     and response['numberReturned'] == count
                     and response['numberMatched'] == count,
                     f'Incomplete GeoMet response: {filename}')
            rows = []
            daily = key.startswith('daily-')
            climate, station = ('1141455', 1105) if daily else ('1141460', 52938)
            for feature in features:
                row = feature['properties']
                _require(row['CLIMATE_IDENTIFIER'] == climate
                         and row['STN_ID'] == station
                         and row['STATION_NAME'] == 'CASTLEGAR A'
                         and row['PROVINCE_CODE'] == 'BC',
                         f'Unexpected GeoMet station identity: {filename}')
                local = datetime.fromisoformat(row['LOCAL_DATE'])
                _require(local.tzinfo is None and 2015 <= local.year <= 2017
                         and row['LOCAL_YEAR'] == local.year
                         and row['LOCAL_MONTH'] == local.month
                         and row['LOCAL_DAY'] == local.day
                         and local.minute == local.second == local.microsecond == 0,
                         f'Unexpected GeoMet local timestamp: {filename}')
                identifier = f'{climate}.{local.year}.{local.month}.{local.day}'
                if daily:
                    _require(local.hour == 0, 'GeoMet daily label is not midnight')
                else:
                    utc = datetime.fromisoformat(row['UTC_DATE'])
                    _require(local.year == int(key.split('-')[2])
                             and row['LOCAL_HOUR'] == local.hour
                             and utc - local == timedelta(hours=8)
                             and row['UTC_YEAR'] == utc.year
                             and row['UTC_MONTH'] == utc.month
                             and row['UTC_DAY'] == utc.day,
                             f'GeoMet hourly UTC/local mismatch: {filename}')
                    identifier += f'.{local.hour}'
                _require(feature['id'] == row['ID'] == identifier,
                         f'Unexpected GeoMet feature identifier: {filename}')
                rows.append(row)
            rows.sort(key=lambda row: row['LOCAL_DATE'])
            _require(len({row['LOCAL_DATE'] for row in rows}) == count,
                     f'Duplicate GeoMet local timestamps: {filename}')
            responses[key] = rows
    daily = responses['daily-1141455']
    expected_days = [(datetime(2015, 1, 1) + timedelta(days=i)).isoformat(sep=' ')
                     for i in range(1096)]
    _require([r['LOCAL_DATE'] for r in daily] == expected_days,
             'GeoMet daily coverage differs from the 1,096-day calendar')
    hourly = sorted((r for key, rows in responses.items() if key.startswith('hourly-')
                     for r in rows), key=lambda row: row['LOCAL_DATE'])
    grid = {datetime(2015, 1, 1) + timedelta(hours=i) for i in range(26304)}
    actual = {datetime.fromisoformat(r['LOCAL_DATE']) for r in hourly}
    _require(len(actual) == len(hourly) == 26259 and actual <= grid
             and len(grid - actual) == 45,
             'GeoMet hourly coverage differs from the pinned 45-missing-row snapshot')
    for year in (2015, 2016, 2017):
        for month in range(1, 13):
            first = datetime(year, month, 1)
            last = (datetime(year + (month == 12), month % 12 + 1, 1)
                    - timedelta(hours=1))
            _require(first in actual and last in actual,
                     'GeoMet hourly month boundary is missing')
    return acquisition, daily, hourly


def read_daily(snapshot=SNAPSHOT):
    """Return 1,096 ordered, unchanged GeoMet daily property dictionaries."""
    return _read(snapshot)[1]


def read_hourly(snapshot=SNAPSHOT):
    """Return the 26,259 ordered observations; do not invent the 45 absent rows."""
    return _read(snapshot)[2]


def source_metadata(snapshot=SNAPSHOT):
    """Return JSON-ready snapshot/member provenance after complete validation."""
    acquisition, _, _ = _read(snapshot)
    path = Path(snapshot).resolve()
    try:
        filename = str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        filename = str(path)
    return dict(file=filename, sha256=SNAPSHOT_SHA256,
        provider='Environment and Climate Change Canada, Meteorological Service of Canada GeoMet',
        responses=acquisition,
        clock='GeoMet LOCAL_DATE is fixed UTC-08:00; UTC_DATE is the hourly observation instant',
        hourly_grid='26,259 source observations; explicitly reindex 26,304 hourly slots, leaving 45 absent rows missing',
        licence_url='https://eccc-msc.github.io/open-data/licence/readme_en/')


def hourly_compatibility_rows(snapshot=SNAPSHOT):
    """Adapt actual observations to the existing internal CSV column headings.

    Raw GeoMet calm direction zero is preserved.  Coordinates retain GeoMet
    precision.  source_file names the actual frozen response, not a legacy CSV.
    """
    fields = (
        ('Flag', 'FLAG'), ('Temp (°C)', 'TEMP'), ('Temp Flag', 'TEMP_FLAG'),
        ('Dew Point Temp (°C)', 'DEW_POINT_TEMP'), ('Dew Point Temp Flag', 'DEW_POINT_TEMP_FLAG'),
        ('Rel Hum (%)', 'RELATIVE_HUMIDITY'), ('Rel Hum Flag', 'RELATIVE_HUMIDITY_FLAG'),
        ('Precip. Amount (mm)', 'PRECIP_AMOUNT'), ('Precip. Amount Flag', 'PRECIP_AMOUNT_FLAG'),
        ('Wind Dir (10s deg)', 'WIND_DIRECTION'), ('Wind Dir Flag', 'WIND_DIRECTION_FLAG'),
        ('Wind Spd (km/h)', 'WIND_SPEED'), ('Wind Spd Flag', 'WIND_SPEED_FLAG'),
        ('Visibility (km)', 'VISIBILITY'), ('Visibility Flag', 'VISIBILITY_FLAG'),
        ('Stn Press (kPa)', 'STATION_PRESSURE'), ('Stn Press Flag', 'STATION_PRESSURE_FLAG'),
        ('Hmdx', 'HUMIDEX'), ('Hmdx Flag', 'HUMIDEX_FLAG'),
        ('Wind Chill', 'WINDCHILL'), ('Wind Chill Flag', 'WINDCHILL_FLAG'),
        ('Weather', 'WEATHER_ENG_DESC'))
    result = []
    for row in read_hourly(snapshot):
        local = datetime.fromisoformat(row['LOCAL_DATE'])
        adapted = {
            'Longitude (x)': str(row['LONGITUDE_DECIMAL_DEGREES']),
            'Latitude (y)': str(row['LATITUDE_DECIMAL_DEGREES']),
            'Station Name': row['STATION_NAME'], 'Climate ID': row['CLIMATE_IDENTIFIER'],
            'Date/Time (LST)': local.strftime('%Y-%m-%d %H:%M'),
            'Year': str(local.year), 'Month': local.strftime('%m'),
            'Day': local.strftime('%d'), 'Time (LST)': local.strftime('%H:%M')}
        adapted.update({heading: '' if row[key] is None else str(row[key])
                        for heading, key in fields})
        adapted['source_file'] = (Path(snapshot).name + '!/' +
            f'hourly-1141460-{local.year}-local-year.json')
        result.append(adapted)
    return result
