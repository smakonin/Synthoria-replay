"""Check that the released transformer study survives every station, feeder and township join."""
import csv
import json
import math
from collections import defaultdict
from pathlib import Path

from transformer_flow_metadata import CASES, CUSTOMER_FIELDS, METERS, OPERATIONS, PARAMETERS, SUMMARY

HERE = Path(__file__).resolve().parent


def read_rows(filename):
    with (HERE / filename).open(newline='', encoding='utf-8-sig') as stream:
        return list(csv.DictReader(stream))


def check(condition, message):
    if not condition:
        raise ValueError(message)


def same(value, text):
    if isinstance(value, bool):
        return str(value).lower() == text.lower()
    if isinstance(value, (int, float)):
        return math.isfinite(value) and value == float(text)
    if value is None:
        return text == ''
    return value == text


def compare_release(yard, town, feeders, station_connections):
    expected_records = dict(parameters=PARAMETERS, transformer_results=OPERATIONS, meter_results=METERS,
                            summary=SUMMARY)
    for collection in [yard, *feeders.values()]:
        check(collection['transformer_flow_records'] == expected_records, 'Incomplete local study links')
    for key, filename in expected_records.items():
        link = town['transformer_flow_study'][key]
        check((HERE.parent/'Maps'/'Draft 03'/link).resolve() == HERE/filename and (HERE/filename).is_file(),
              f'Broken township study link: {key}')

    features = [f['properties'] for f in town['features']]
    assets = {p['id']: p for p in features if 'id' in p}
    customers = {p['home_id']: p for p in features if p['layer'] == 'home'}
    customers.update({p['id']: p for p in features if p['layer'] == 'facility'})
    params = read_rows(PARAMETERS)
    xfm = read_rows(OPERATIONS)
    meter_cases = read_rows(METERS)
    case_keys = set(CASES)
    devices = {p['id'] for p in features if p['layer'] == 'distribution_transformer'
               or p.get('equipment_type') == 'power_transformer'}
    check(len(devices) == len(params) == 19 and {r['transformer_id'] for r in params} == devices,
          'Parameter register must cover T1 and all 18 service transformers')
    for row in params:
        p = assets[row['transformer_id']]
        embedded = p['transformer_parameters']
        check(p['transformer_parameter_record'] == PARAMETERS and p['transformer_operating_record'] == OPERATIONS
              and set(embedded) == set(row) - {'transformer_id'}
              and all(same(v, row[k]) for k, v in embedded.items()),
              f"{p['id']}: equipment parameter or reference mismatch")
    pairs = {(r['transformer_id'], r['case']) for r in xfm}
    check(len(pairs) == len(xfm) and pairs == {(d, c) for d in devices for c in case_keys},
          'Incomplete transformer case coverage')
    for row in xfm:
        p = assets[row['transformer_id']]
        result = p['transformer_operating_cases'][row['case']]
        check(set(result) == set(row) - {'transformer_id', 'case'}
              and all(same(v, row[k]) for k, v in result.items()),
              f"{p['id']}: embedded transformer result differs")
        check(abs(result['core_loss_kw'] + result['load_loss_kw'] - result['total_loss_kw']) < .00001,
              f"{p['id']}: transformer losses do not reconcile")

    study = json.loads((HERE / SUMMARY).read_text())
    station_id = study['station_transformer_id']
    check(assets[station_id]['voltage_control'] == study['voltage_control'],
          'Station tap policy differs between T1 equipment and study summary')
    links = [r for r in station_connections if r['transformer_operating_record']]
    check(len(links) == 1 and links[0]['device_id'] == station_id
          and links[0]['transformer_parameter_record'] == PARAMETERS
          and assets[links[0]['connection_id']]['transformer_operating_record'] == OPERATIONS,
          'Station register must link T1 to its operating and parameter schedules')
    services = {s['meter_id']: s for f in feeders for s in read_rows(f'{f} service connections.csv')}
    pairs = {(r['meter_id'], r['case']) for r in meter_cases}
    check(len(services) == 59 and len(pairs) == len(meter_cases)
          and pairs == {(m, c) for m in services for c in case_keys}, 'Incomplete meter case coverage')
    allocated = defaultdict(float)
    for r in meter_cases:
        meter, case = r['meter_id'], r['case']
        s = services[meter]
        point = assets[s['service_point_id']]
        result = point['supply_to_meter_cases'][case]
        check(all(s[k] == r[k] for k in ('transformer_id', 'customer_id', 'feeder_id'))
              and point['meter_id'] == meter
              and point['transformer_meter_record'] == s['transformer_meter_record'] == METERS
              and point['station_transformer_id'] == s['station_transformer_id'] == station_id
              and all(same(v, r[k]) and same(v, s[f'supply_{case}_{k}']) for k, v in result.items()),
              f'{meter}: study, service, and point disagree in {case}')
        owner = customers[r['customer_id']]
        targets = [owner]
        if owner['layer'] == 'home':
            building = assets[owner['building_id']]
            check(building['layer'] == 'residential_building' and building['electric_meter_id'] == meter,
                  f'{meter}: physical building mismatch')
            targets.append(building)
        for target in targets:
            summary = target['supply_to_meter_cases'][case]
            check(target['service_point_id'] == point['id'] and target['transformer_id'] == r['transformer_id']
                  and target['station_transformer_id'] == station_id and target['transformer_meter_record'] == METERS
                  and all(same(summary[k], r[k]) for k in CUSTOMER_FIELDS)
                  and abs(summary['total_allocated_loss_kw']
                          - sum(v for k, v in result.items() if k.startswith('allocated_'))) < .000004,
                  f'{meter}: customer/building link, voltage or loss mismatch in {case}')
        for role, owner in [('station', station_id), ('service', r['transformer_id'])]:
            for kind in ['core', 'load']:
                allocated[owner, case, kind] += result[f'allocated_{role}_{kind}_loss_kw']
    for row in xfm:
        for kind in ['core', 'load']:
            check(abs(allocated[row['transformer_id'], row['case'], kind] - float(row[f'{kind}_loss_kw'])) < .001,
                  f"{row['transformer_id']} {row['case']}: allocated {kind} loss differs from equipment")
    return {'transformers_checked': len(devices), 'meter_cases_checked': len(meter_cases)}
