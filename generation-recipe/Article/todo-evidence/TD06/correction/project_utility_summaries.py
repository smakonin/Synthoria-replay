"""Preserve approved flat schema/units for changed utility summaries and CCID."""
import argparse
import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path

import numpy as np
import pandas as pd

from replay_utilities import ROOT, WORK, TREE, RUN, EVIDENCE, CHANGED, N, sha, write
from rebuild_bills import field_hash, read

OUTPUT = WORK / 'utility-summary-flat-stage'
LOCAL = timezone(timedelta(hours=-8))


def save(name, header, rows, retain=False):
    target = OUTPUT / name
    old_header, old = read(ROOT / 'final_final' / name)
    assert header == old_header
    check = {'file': name, 'rows': len(rows)}
    if retain:
        a = [r for r in old if r['HOME_ID'] not in CHANGED]
        b = [r for r in rows if r['HOME_ID'] not in CHANGED]
        assert field_hash(header, a) == field_hash(header, b)
        check.update(retained54_rows=len(b), retained54_field_sha256=field_hash(header, a))
    with target.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, header)
        writer.writeheader(); writer.writerows(rows)
    check['sha256'] = sha(target)
    return check


def clock(row):
    stamp = datetime.fromisoformat(row['timestamp_utc'].replace('Z', '+00:00'))
    local = stamp.astimezone(LOCAL)
    return {'TIMESTAMP_UTC': str(int(stamp.timestamp())), 'LOCAL_DATE': str(local.date()),
            'LOCAL_TIME': local.strftime('%H:%M:%S')}


def household():
    stage = RUN / 'release-staging'
    result = []
    name = 'household-water-heater-checkpoints.csv'
    header, old = read(ROOT / 'final_final' / name)
    _, sources = read(stage / 'household-water-heater-node-checkpoints.csv')
    rows = [r for r in old if r['HOME_ID'] not in CHANGED]
    for row in sources:
        if row['home_id'] not in CHANGED:
            continue
        item = dict(clock(row), HOME_ID=row['home_id'], MINUTE_INDEX=row['minute_index'], BURNER_STATE=row['burner_state'])
        item.update({f'NODE{i:02}': str(Decimal(row[f'node{i:02}_C']).quantize(Decimal('.1'))) for i in range(40)})
        rows.append(item)
    rows.sort(key=lambda r: (int(r['TIMESTAMP_UTC']), r['HOME_ID']))
    assert len(rows) == 61432
    result.append(save(name, header, rows, True))
    name = 'household-water-delivery-summary.csv'
    header, old = read(ROOT / 'final_final' / name)
    summary = json.loads((stage / 'household-water-delivery-target-summary.json').read_text())
    rows = [r for r in old if r['HOME_ID'] not in CHANGED]
    for home in summary['homes']:
        if home['home_id'] not in CHANGED:
            continue
        for target in [40, 30]:
            rows.append({'HOME_ID': home['home_id'], 'TARGET_TEMPERATURE': f'{target:.1f}',
                'REQUEST_MINUTES': str(home[f'positive_{target}C_request_home_minutes']),
                'MINUTES_WITH_SHORTFALL': str(home[f'missed_{target}C_any_substep_home_minutes']),
                'SHORTFALL_DURATION': format(home[f'missed_{target}C_fractional_duration_minutes'], '.15g'),
                'MINIMUM_DELIVERED_TEMPERATURE': format(home[f'minimum_{target}C_substep_delivery_C'], '.1f'),
                'UNMET_HEAT': format(Decimal(str(home[f'unmet_requested_{target}C_sensible_heat_kWh'])) * 1000, '.2f')})
    # Existing summary is ordered by household, then40C followed by30C.
    rows.sort(key=lambda r: (r['HOME_ID'], -float(r['TARGET_TEMPERATURE'])))
    result.append(save(name, header, rows, True))
    name = 'household-water-heater-exceptions.csv'
    # Both corrected homes retain zero exceptions; preserve this whole flat file.
    _, new_exceptions = read(stage / 'household-water-heater-exceptions.csv')
    _, old_exceptions = read(ROOT / 'final_dataset/household-water-heater-exceptions.csv')
    assert new_exceptions == old_exceptions
    header, rows = read(ROOT / 'final_final' / name)
    result.append(save(name, header, rows, True))
    write(EVIDENCE / 'flat-household-summary-projection.json', {
        'files': result, 'all54_retained_fields_unchanged': True,
        'checkpoint_temperature_precision_C': '.1', 'delivery_unmet_heat_unit': 'Wh, two decimals',
        'driver_sha256': sha(Path(__file__))})
    print(json.dumps(result, indent=2))


def watershed():
    assert (EVIDENCE / 'watershed-correction.json').exists()
    source = TREE / 'final_dataset/cedar-creek-watershed'
    result = []
    name = 'annual-water.csv'
    header, _ = read(ROOT / 'final_final' / name)
    _, annual = read(source / 'annual-water-balance-litres.csv')
    rows = []
    for row in annual:
        values = {'HOUSEHOLD_DOMESTIC': Decimal(row['ccid_domestic_l']) + Decimal(row['private_streams_domestic_l']),
                  'HOUSEHOLD_IRRIGATION': Decimal(row['ccid_lawn_l']) + Decimal(row['private_streams_lawn_l']),
                  'GRASSHOPPERS': Decimal(row['grasshoppers_water_l']),
                  'DISTRICT_DISTRIBUTION_LOSS': Decimal(row['ccid_distribution_loss_l']),
                  'DISTRICT_WITHDRAWAL': Decimal(row['ccid_withdrawal_l']),
                  'MILL_WITHDRAWAL': Decimal(row['faux_mill_cedar_river_l']), 'TOWNSHIP_TOTAL': Decimal(row['township_total_l'])}
        rows.append({'YEAR': row['year'], **{k: str(round(v * 1000)) for k, v in values.items()}})
    result.append(save(name, header, rows))
    name = 'ccid-storage-scenarios.csv'
    header, _ = read(ROOT / 'final_final' / name)
    _, scenarios = read(source / 'intake-storage-scenarios.csv')
    rows = [{'YEAR': r['year'], 'SCENARIO': r['scenario'], 'USABLE_CAPACITY': str(round(Decimal(r['usable_storage_m3']))),
             'SUMMER_INTAKE_LIMIT': format(Decimal(r['summer_raw_available_l_s']), '.2f'),
             'REQUIRED_STORAGE': format(Decimal(r['required_usable_m3']), '.2f'),
             'MINIMUM_STORED': format(Decimal(r['minimum_stored_m3']), '.2f'),
             'UNSERVED_DEMAND': format(Decimal(r['unserved_m3']), '.2f')} for r in scenarios]
    result.append(save(name, header, rows))
    name = 'ccid-water-operations.csv'
    target = OUTPUT / name
    columns = {'RAW_INTAKE': 'ccid_raw_intake_l', 'TREATMENT_LOSS': 'ccid_treatment_loss_l',
               'TREATED_INFLOW': 'ccid_treated_inflow_l', 'DISTRICT_DEMAND': 'ccid_withdrawal_l',
               'STORED_WATER': 'ccid_tank_end_m3'}
    expected_header, _ = read(ROOT / 'final_final' / name) if False else (None, None)
    with (ROOT / 'final_final' / name).open() as stream:
        expected_header = next(csv.reader(stream))
    position = 0
    with target.open('w', newline='') as stream:
        for frame in pd.read_csv(source / 'watershed-water-use-minute.csv',
                                 usecols=['timestamp_utc', 'datetime_local'] + list(columns.values()), chunksize=64000):
            end = position + len(frame)
            minutes = np.arange(position, end)
            utc = np.datetime64('2015-01-01T08:00:00', 's') + minutes * np.timedelta64(60, 's')
            local = np.datetime_as_string(utc - np.timedelta64(8, 'h'), unit='s')
            assert np.array_equal(frame.timestamp_utc, np.char.add(np.datetime_as_string(utc, unit='s'), 'Z'))
            values = {'TIMESTAMP_UTC': 1420099200 + 60 * minutes,
                      'LOCAL_DATE': np.array([r[:10] for r in local]), 'LOCAL_TIME': np.array([r[11:] for r in local])}
            for k, v in columns.items():
                values[k] = np.rint(frame[v].to_numpy() * (1e6 if k == 'STORED_WATER' else 1000)).astype('int64')
            out = pd.DataFrame(values, columns=expected_header)
            out.to_csv(stream, index=False, header=position == 0, lineterminator='\r\n')
            position = end
    assert position == N
    # Independent serialized comparison to the unrounded model's service series.
    maximum = 0.
    for actual, expected in zip(pd.read_csv(target, chunksize=64000),
                                pd.read_csv(source / 'watershed-water-use-minute.csv', usecols=list(columns.values()), chunksize=64000), strict=True):
        for k, v in columns.items():
            error = float(np.abs(actual[k].to_numpy() - expected[v].to_numpy() * (1e6 if k == 'STORED_WATER' else 1000)).max())
            assert error <= .500001
            maximum = max(maximum, error)
    result.append({'file': name, 'rows': N, 'sha256': sha(target), 'max_rounding_error_mL': maximum})
    write(EVIDENCE / 'flat-watershed-projection.json', {'files': result,
        'water_volumes_unit': 'mL integers', 'stored_water_unit': 'mL integers',
        'storage_scenario_units': 'm3, two decimals; summer intake L/s, two decimals',
        'driver_sha256': sha(Path(__file__))})
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('phase', choices=['household', 'watershed'])
    a = p.parse_args()
    OUTPUT.mkdir(exist_ok=True)
    (household if a.phase == 'household' else watershed)()
