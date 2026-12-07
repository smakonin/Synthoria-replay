"""Attach four transformer-inclusive operating points to the physical network and billing meters."""
import csv
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
PARAMETERS = 'transformer-electrical-parameters.csv'
OPERATIONS = 'transformer-operating-results.csv'
METERS = 'transformer-meter-results.csv'
SUMMARY = 'transformer-flow-summary.json'
CASES = ('import', 'export', 'station_peak', 'f2_peak')
PARAM_NUMBERS = (
    'unit_kva', 'rated_kva', 'no_load_loss_w', 'rated_load_loss_w', 'impedance_pct',
    'resistance_pct', 'reactance_pct', 'excitation_current_pct',
)
OPERATING_NUMBERS = (
    'core_loss_kw', 'load_loss_kw', 'total_loss_kw', 'magnetizing_kvar', 'leakage_kvar', 'loading_pct',
    'max_winding_voltage_drop_pct', 'max_winding_voltage_rise_pct', 'primary_ln_min_v',
    'primary_ln_max_v', 'primary_ll_min_v', 'primary_ll_max_v', 'secondary_ln_min_v',
    'secondary_ln_max_v', 'secondary_ll_min_v', 'secondary_ll_max_v', 'ideal_secondary_ln_min_v',
    'ideal_secondary_ln_max_v', 'ideal_secondary_ll_min_v', 'ideal_secondary_ll_max_v', 'station_boost_pct',
)
METER_NUMBERS = (
    'import_kw', 'meter_ln_min_v', 'meter_ln_max_v', 'meter_ll_min_v', 'meter_ll_max_v',
    'drop_pct', 'rise_pct', 'allocated_line_loss_kw', 'allocated_service_core_loss_kw',
    'allocated_service_load_loss_kw', 'allocated_station_core_loss_kw',
    'allocated_station_load_loss_kw', 'total_allocated_loss_kw', 'station_boost_pct',
    'neutral_tap_drop_pct', 'neutral_tap_rise_pct', 'source_to_meter_drop_pct',
    'source_to_meter_rise_pct',
)
CUSTOMER_FIELDS = ('meter_ln_min_v', 'meter_ln_max_v', 'meter_ll_min_v', 'meter_ll_max_v',
                   'drop_pct', 'rise_pct', 'source_to_meter_drop_pct', 'source_to_meter_rise_pct',
                   'within_normal_range', 'total_allocated_loss_kw')


def rows(filename):
    with (HERE / filename).open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def study_records(prefix=''):
    return {'parameters': prefix + PARAMETERS, 'transformer_results': prefix + OPERATIONS,
            'meter_results': prefix + METERS, 'summary': prefix + SUMMARY}


def case_rows(filename, key, ids):
    records = {i: {} for i in ids}
    for row in rows(filename):
        ident, case = row[key], row['case']
        if ident not in ids:
            continue
        if case in records[ident] or case not in CASES:
            raise ValueError(f'{filename}: duplicate or unknown case for {ident}: {case}')
        records[ident][case] = row
    if any(set(records[i]) != set(CASES) for i in ids):
        raise ValueError(f'{filename}: missing one or more operating cases')
    return records


def numeric(record, keys):
    values = {k: float(record[k]) for k in keys}
    if not all(math.isfinite(v) for v in values.values()):
        raise ValueError(f'Nonfinite transformer-study value: {record}')
    return values


def normal_flag(text):
    if text.lower() not in ('true', 'false'):
        raise ValueError(f'Invalid normal-voltage flag {text!r}')
    return text.lower() == 'true'


def apply_equipment(assets, transformers):
    parameters = [r for r in rows(PARAMETERS) if r['transformer_id'] in transformers]
    if {r['transformer_id'] for r in parameters} != transformers or len(parameters) != len(transformers):
        raise ValueError('Transformer parameters must identify every mapped unit or bank once')
    operating = case_rows(OPERATIONS, 'transformer_id', transformers)
    for record in parameters:
        ident = record['transformer_id']
        asset = assets[ident]
        params = dict(record)
        del params['transformer_id']
        params.update(numeric(record, [k for k in PARAM_NUMBERS if record[k] != '']))
        if record['excitation_current_pct'] == '':
            params['excitation_current_pct'] = None
        params['unit_count'] = int(record['unit_count'])
        kva = asset['nameplate_kva'] if 'nameplate_kva' in asset else 1000 * asset['nameplate_mva']
        if not math.isclose(kva, params['rated_kva']):
            raise ValueError(f'{ident}: electrical-model rating differs from the mapped transformer')
        cases = {}
        for case, r in operating[ident].items():
            # A single-phase unit fed phase-to-neutral has no primary L-L terminal pair.
            absent = ('primary_ll_min_v', 'primary_ll_max_v') if asset.get('primary_supply_phases') == 1 else ()
            if any(r[k] for k in absent):
                raise ValueError(f'{ident}: single-phase primary should only report phase-to-neutral voltage')
            cases[case] = numeric(r, [k for k in OPERATING_NUMBERS if k not in absent])
            cases[case].update(dict.fromkeys(absent))
            cases[case]['station_tap_position'] = int(r['station_tap_position'])
        asset.update(transformer_parameter_record=PARAMETERS, transformer_operating_record=OPERATIONS,
                     transformer_parameters=params, transformer_operating_cases=cases)


def apply_station_flow(yard, connections):
    summary = json.loads((HERE / SUMMARY).read_text())
    station_tx = summary['station_transformer_id']
    assets = {f['properties']['id']: f['properties'] for f in yard['features']}
    if assets[station_tx].get('equipment_type') != 'power_transformer':
        raise ValueError('The modeled station transformer must be present in the station yard')
    apply_equipment(assets, {station_tx})
    assets[station_tx]['voltage_control'] = summary['voltage_control']
    yard['transformer_flow_records'] = study_records()
    # A device link is an electrical join. The transformer equipment owns the
    # operating losses, so graph consumers can sum each physical asset once.
    for row in connections:
        owner = row['device_id'] == station_tx
        row['transformer_parameter_record'] = PARAMETERS if owner else ''
        row['transformer_operating_record'] = OPERATIONS if owner else ''
        if owner:
            assets[row['connection_id']].update(transformer_parameter_record=PARAMETERS,
                                                transformer_operating_record=OPERATIONS)
    for asset in assets.values():
        if asset.get('equipment_type') == 'distribution_bus' or (
                asset['layer'] == 'station_terminal' and asset['voltage_domain'] == 'distribution'):
            asset.update(operating_voltage_transformer_id=station_tx,
                         operating_voltage_winding='secondary', transformer_operating_record=OPERATIONS)


def apply_feeder_flow(network, services):
    assets = {f['properties']['id']: f['properties'] for f in network['features']}
    transformers = {p['id'] for p in assets.values() if p['layer'] == 'distribution_transformer'}
    apply_equipment(assets, transformers)
    records = case_rows(METERS, 'meter_id', {s['meter_id'] for s in services})
    station_tx = json.loads((HERE / SUMMARY).read_text())['station_transformer_id']
    network['transformer_flow_records'] = study_records()
    for service in services:
        meter = service['meter_id']
        cases = {}
        for case, row in records[meter].items():
            if any(row[k] != service[k] for k in ('customer_id', 'feeder_id', 'transformer_id')):
                raise ValueError(f'{meter}: transformer study and service register disagree')
            cases[case] = dict(**numeric(row, METER_NUMBERS),
                               within_normal_range=normal_flag(row['within_normal_range']),
                               neutral_tap_within_normal_range=normal_flag(row['neutral_tap_within_normal_range']),
                               station_tap_position=int(row['station_tap_position']))
            for field, value in cases[case].items():
                service[f'supply_{case}_{field}'] = value
        service.update(station_transformer_id=station_tx, transformer_meter_record=METERS)
        assets[service['service_point_id']].update(station_transformer_id=station_tx,
                                                    transformer_meter_record=METERS,
                                                    supply_to_meter_cases=cases)
    network['design_assumptions']['transformer_flow'] = (
        'supply_to_meter_cases includes the common station transformer, feeder conductors, '
        'service transformer and final service conductors. Signed import_kw is net real meter demand. '
        'drop_pct and rise_pct compare the meter to nominal voltage. source_to_meter_drop_pct and '
        'source_to_meter_rise_pct use the ideal source at the selected station tap. '
        'Allocated losses are nonnegative and additive across meters. The conductor-only '
        'comparison remains in meter_study_record. Operating voltages and losses are snapshots.')


def customer_flow_summary(point):
    cases = point['supply_to_meter_cases']
    summary = {}
    for case, result in cases.items():
        summary[case] = {k: result[k] for k in CUSTOMER_FIELDS}
    return dict(station_transformer_id=point['station_transformer_id'],
                transformer_meter_record=point['transformer_meter_record'],
                supply_to_meter_cases=summary)
