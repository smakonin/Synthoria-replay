"""Check conductor schedule, additive loss allocation, 3D run length and meter joins."""
import json
import math

from feeder_conductor_metadata import (
    CATALOGUE, LAYERS, METER_NUMBERS, METER_RECORD, SEGMENT_NUMBERS, SEGMENT_RECORD,
    rows_by_id, segment_path,
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_balanced_mill(network, assets, record, cases):
    """Solve the balanced, single-load F1 as one series impedance on the 600 V base."""
    nominal = float(record['nominal_ll_v'])
    ratio = nominal / (network['primary_nominal_kv_ll'] * 1000)
    impedance = 0j
    for key in record['path_segment_ids'].split('|'):
        line = assets[key]
        z = complex(line['phase_r_ohm_km'],line['phase_x_ohm_km'])
        z *= line['electrical_length_m'] / (1000 * line['parallel_sets'])
        impedance += z * ratio**2 if line['layer'].startswith('primary') else z
    pf = float(rows_by_id(SEGMENT_RECORD.parent / network['service_transformer_sizing_record'],
                          'transformer_id')[record['transformer_id']]['import_power_factor'])
    for case in cases:
        watts = 1000 * float(record[f'{case}_kw']) / 3
        load = complex(watts, watts * math.tan(math.acos(pf)))
        # For V0 = V + Z conj(S/V), the high-voltage solution is a quadratic in |V|².
        b = nominal**2 / 3 - 2 * (impedance * load.conjugate()).real
        discriminant = b*b - 4 * abs(impedance*load)**2
        require(discriminant >= 0, f'F1: no balanced {case} voltage solution')
        v_squared = (b + math.sqrt(discriminant)) / 2
        ll = math.sqrt(3 * v_squared)
        loss_kw = 3 * impedance.real * abs(load)**2 / (1000 * v_squared)
        require(abs(ll - float(record[f'{case}_meter_ll_min_v'])) < .0001
                and abs(loss_kw - float(record[f'{case}_allocated_loss_kw'])) < .00001,
                f'F1: {case} mill voltage or loss differs from independent balanced circuit solution')


def check_conductor_results(network, services, feeder):
    segments = rows_by_id(SEGMENT_RECORD, 'segment_id', feeder)
    meters = rows_by_id(METER_RECORD, 'meter_id', feeder)
    catalogue = rows_by_id(CATALOGUE, 'conductor_code')
    assets = {f['properties']['id']: f['properties'] for f in network['features']}
    require(network['conductor_sizing_record'] == SEGMENT_RECORD.name
            and network['conductor_catalogue'] == CATALOGUE.name
            and network['meter_study_record'] == METER_RECORD.name, f'{feeder}: missing source record')
    summary = json.loads((SEGMENT_RECORD.parent / network['conductor_study_summary']).read_text())
    limits = summary['limits']
    allowed_loading = 100 * limits['max_fraction_of_screening_ampacity']
    require(set(segments) == {k for k,a in assets.items() if a['layer'] in LAYERS}
            and set(meters) == {r['meter_id'] for r in services}, f'{feeder}: incomplete conductor study')
    paths = {s['meter_id']: segment_path(s) for s in services}
    for k, record in segments.items():
        p = assets[k]
        cable = catalogue[record['conductor_code']]
        require(all(float(record[name]) == p[name] for name in SEGMENT_NUMBERS)
                and all(p[name] == record[name] for name in ('conductor_code','phase_set','gauge','material'))
                and all(p[name] == cable[name] for name in ('gauge','material','neutral_gauge','neutral_material','construction'))
                and int(record['parallel_sets']) == p['parallel_sets'] >= 1
                and p['neutral_ampacity_per_set_a'] == float(cable['neutral_ampacity_per_set_a'])
                and p['conductor_sizing_record'] == SEGMENT_RECORD.name, f'{k}: conductor schedule disagreement')
        downstream = {meter for meter,path in paths.items() if k in path}
        require(downstream == set(filter(None, record['downstream_meter_ids'].split('|')))
                and p['downstream_meter_count'] == len(downstream), f'{k}: incorrect downstream meters')
        require(all(p[name] >= 0 for name in ('peak_current_a','peak_loading_pct','import_loss_kw','export_loss_kw')),
                f'{k}: invalid current or loss')
        require(p['peak_loading_pct'] <= allowed_loading + .0001, f'{k}: thermal screening limit exceeded')
        if not downstream:
            require(p['import_loss_kw'] == p['export_loss_kw'] == p['peak_current_a'] == 0,
                    f'{k}: unloaded span has nonzero current or loss')
        points = p['elevation_profile_m']
        require(points[0] == [0,p['from_attachment_height_agl_m']] and points[-1][0] == p['length_m']
                and all(b[0]>=a[0] for a,b in zip(points,points[1:])), f'{k}: invalid 3D chainage')
        if p.get('installation') == 'underground':
            depth = -p['burial_depth_m']
            require(points[1:-1] == [[0,depth],[p['length_m'],depth]], f'{k}: missing underground riser')
        if p['layer'] == 'service_drop':
            require(points[-1][1] == assets[p['to_node_id']]['meter_height_agl_m'], f'{k}: meter lead missing')
        run = sum(math.dist(a,b) for a,b in zip(points,points[1:]))
        require(math.isclose(run, p['electrical_length_m'], abs_tol=.011), f'{k}: length disagrees with 3D run')

    for service in services:
        meter = service['meter_id']
        p = assets[service['service_point_id']]
        tx = assets[service['transformer_id']]
        record = meters[meter]
        require(record['path_segment_ids'].split('|') == paths[meter]
                and record['customer_id'] == service['customer_id']
                and record['transformer_id'] == tx['id']
                and record['primary_phase_set'] == tx['primary_phase_set'] == p['primary_phase_set'] == service['primary_phase_set']
                and p['meter_study_record'] == service['meter_study_record'] == METER_RECORD.name,
                f'{meter}: meter study linkage failed')
        require(all(p[key] == float(service[key]) == float(record[key]) for key in METER_NUMBERS),
                f'{meter}: load, voltage or loss result disagreement')
        # Nominal wye magnitudes use the exact L-L / sqrt(3) in the load flow.
        ll = tx['secondary_voltage_ll_v']
        ln = ll / (2 if tx['secondary_phases'] == 1 else math.sqrt(3))
        drop = 100 * (1 - min(p['import_meter_ll_min_v']/ll,p['import_meter_ln_min_v']/ln))
        rise = 100 * (max(p['export_meter_ll_max_v']/ll,p['export_meter_ln_max_v']/ln) - 1)
        require(abs(drop-p['import_drop_pct']) < .002 and abs(rise-p['export_rise_pct']) < .002,
                f'{meter}: voltages and reported drop/rise disagree')
        for case in summary['cases']:
            require(max(float(record[f'{case}_drop_pct']),float(record[f'{case}_rise_pct']))
                    <= limits['worst_conductor_drop_or_rise_pct'] + .0001
                    and record[f'{case}_within_normal_range'] == 'True', f'{meter}: {case} voltage screen failed')
    for scenario in ('import','export','station_peak','f2_peak'):
        conductor_sum = sum(float(s[f'{scenario}_loss_kw']) for s in segments.values())
        meter_sum = sum(float(m[f'{scenario}_allocated_loss_kw']) for m in meters.values())
        require(math.isclose(conductor_sum,meter_sum,abs_tol=.001)
                and math.isclose(conductor_sum,summary['cases'][scenario][feeder]['conductor_loss_kw'],abs_tol=.001),
                f'{feeder}: {scenario} meter allocations do not reconcile to physical conductor losses')
    for p in assets.values():
        if p['layer'] == 'customer_circuit':
            require('conductor_sizing_record' not in p and 'import_loss_kw' not in p,
                    f"{p['id']}: behind-meter circuit included in feeder study")
    if feeder == 'F1':
        mill, = meters.values()
        check_balanced_mill(network, assets, mill, summary['cases'])
