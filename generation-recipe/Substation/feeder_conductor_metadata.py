"""Join line-study design cases to physical feeder segments and metered service paths."""
import csv
import math
from collections import defaultdict
from pathlib import Path

from conductor_geometry import electrical_length_m, elevation_profile, wall_to_meter_m

SUB = Path(__file__).resolve().parent
SEGMENT_RECORD = SUB / 'feeder-conductors.csv'
METER_RECORD = SUB / 'meter-voltage-loss.csv'
CATALOGUE = SUB / 'conductor-catalogue.csv'
LAYERS = {'primary_span', 'primary_cable', 'secondary_span', 'service_drop'}
SEGMENT_NUMBERS = (
    'electrical_length_m', 'phase_r_ohm_km', 'phase_x_ohm_km', 'neutral_r_ohm_km',
    'neutral_x_ohm_km', 'ampacity_per_set_a', 'peak_current_a', 'peak_neutral_a',
    'peak_loading_pct', 'import_loss_kw', 'export_loss_kw', 'station_peak_loss_kw', 'f2_peak_loss_kw',
)
METER_NUMBERS = (
    'import_kw', 'export_kw', 'import_drop_pct', 'export_rise_pct',
    'import_meter_ll_min_v', 'import_meter_ln_min_v', 'export_meter_ll_max_v',
    'export_meter_ln_max_v', 'import_allocated_loss_kw', 'export_allocated_loss_kw',
    'primary_length_m', 'secondary_length_m', 'voltage_base_ln_v', 'station_peak_drop_pct', 'f2_peak_drop_pct',
    'station_peak_allocated_loss_kw', 'f2_peak_allocated_loss_kw',
)


def rows_by_id(path, key, feeder=None):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = [r for r in csv.DictReader(stream) if feeder is None or r['feeder_id'] == feeder]
    by_id = {r[key]: r for r in rows}
    if len(rows) != len(by_id):
        raise ValueError(f'{path.name}: duplicate {key}')
    return by_id


def numbers(row, keys):
    result = {k: float(row[k]) for k in keys}
    if not all(math.isfinite(v) for v in result.values()):
        raise ValueError(f'Invalid numeric study value: {row}')
    return result


def segment_path(service):
    fields = ('primary_span_ids', 'primary_cable_ids', 'secondary_span_ids', 'service_drop_id')
    return [i for field in fields for i in service.get(field, '').split('|') if i]


def apply_conductor_study(network, services):
    feeder, = {s['feeder_id'] for s in services}
    if not SEGMENT_RECORD.is_file() or not METER_RECORD.is_file():
        raise FileNotFoundError(
            'Build both feeders with --topology-only, run size_feeder_conductors.py with the HUE '
            'directory, then run both feeder builders again to attach the study results.')
    segment_rows = rows_by_id(SEGMENT_RECORD, 'segment_id', feeder)
    meter_rows = rows_by_id(METER_RECORD, 'meter_id', feeder)
    catalogue = rows_by_id(CATALOGUE, 'conductor_code')
    assets = {f['properties']['id']: f['properties'] for f in network['features']}
    segments = {key: p for key, p in assets.items() if p['layer'] in LAYERS}
    if set(segments) != set(segment_rows) or {s['meter_id'] for s in services} != set(meter_rows):
        raise ValueError(f'{feeder}: sizing study differs from the current feeder inventory')
    downstream = defaultdict(set)
    tx_phases = {}
    for service in services:
        meter, tx = service['meter_id'], service['transformer_id']
        record = meter_rows[meter]
        path = segment_path(service)
        if (record['customer_id'] != service['customer_id'] or record['transformer_id'] != tx
                or path != record['path_segment_ids'].split('|')
                or float(record['nominal_ll_v']) != float(service['secondary_voltage_ll_v'])
                or float(record['nominal_ln_v']) != float(service['secondary_voltage_ln_v'])):
            raise ValueError(f'{meter}: study path or service voltage differs from topology')
        for key in path:
            downstream[key].add(meter)
        phase_set = record['primary_phase_set']
        if tx in tx_phases and tx_phases[tx] != phase_set:
            raise ValueError(f'{tx}: conflicting primary phases across customers')
        tx_phases[tx] = phase_set
        data = dict(meter_study_record=METER_RECORD.name, primary_phase_set=phase_set,
                    **numbers(record, METER_NUMBERS))
        assets[service['service_point_id']].update(data)
        service.update(data)
    for tx, phases in tx_phases.items():
        assets[tx]['primary_phase_set'] = phases
    for key, p in segments.items():
        record = segment_rows[key]
        code = record['conductor_code']
        construction = catalogue[code]
        terminal = assets.get(p['to_node_id'])
        if (record['layer'] != p['layer'] or record['from_node_id'] != p['from_node_id']
                or record['to_node_id'] != p['to_node_id']
                or set(filter(None, record['downstream_meter_ids'].split('|'))) != downstream[key]
                or not math.isclose(float(record['route_length_m']), p['length_m'], abs_tol=.011)
                or not math.isclose(float(record['electrical_length_m']), electrical_length_m(p, terminal), abs_tol=.011)):
            raise ValueError(f'{key}: recalculation required after geometry or service assignment changed')
        p.update(numbers(record, SEGMENT_NUMBERS))
        p.update(conductor_sizing_record=SEGMENT_RECORD.name, conductor_code=code,
                 phase_set=record['phase_set'], parallel_sets=int(record['parallel_sets']),
                 gauge=record['gauge'], material=record['material'],
                 neutral_gauge=construction['neutral_gauge'], neutral_material=construction['neutral_material'],
                 construction=construction['construction'], sizing_basis=record['sizing_basis'],
                 downstream_meter_count=len(downstream[key]),
                 neutral_ampacity_per_set_a=float(construction['neutral_ampacity_per_set_a']),
                 elevation_profile_m=elevation_profile(p, terminal))
        if p['layer'] == 'service_drop' and p.get('installation') == 'overhead':
            p['wall_to_meter_m'] = round(wall_to_meter_m(p, terminal), 3)
    network.update(conductor_sizing_record=SEGMENT_RECORD.name, conductor_catalogue=CATALOGUE.name,
                   meter_study_record=METER_RECORD.name, conductor_study_summary='feeder-conductor-summary.json')
    network['design_assumptions']['conductor_lengths'] = (
        'length_m is horizontal route length. electrical_length_m is the one-way modelled run on '
        'flat terrain. Overhead spans use the slope between attachment heights. Underground cables '
        'include both risers to burial depth. Overhead residential drops include the vertical '
        'lead from wall attachment to the meter at the same map point. elevation_profile_m gives '
        '[horizontal distance along the mapped polyline, height above local ground] pairs in metres. '
        'Repeated distances mark vertical transitions. Sag and slack are excluded.')
    network['design_assumptions']['conductor_study'] = (
        'Segment import_loss_kw and export_loss_kw refer to whole-segment losses in the respective '
        'design cases. Each service point records its allocated share of feeder conductor loss. '
        'The study begins at the feeder takeoff and ends at the revenue meter. Material, gauge, '
        'neutral construction, ohms per kilometre and ampacity are specified per cable set. '
        'Parallel sets share current equally in the model. phase_set identifies connected phase '
        'conductors; the separate neutral is included in the impedance and loss calculation.')
