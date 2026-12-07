"""Independent checks linking the service-transformer schedule, twin assets and meter paths."""
import csv
import math
from pathlib import Path


def require(test, message):
    if not test:
        raise ValueError(message)


def check_service_voltages(network, service_rows, feeder, mill_loads=()):
    schedule = Path(__file__).with_name('service-transformer-ratings.csv')
    require(network['service_transformer_sizing_record'] == schedule.name,
            f'{feeder}: missing service sizing schedule reference')
    with schedule.open(encoding='utf-8-sig', newline='') as stream:
        rows = [r for r in csv.DictReader(stream) if r['feeder_id'] == feeder]
    ratings = {r['transformer_id']: r for r in rows}
    assets = {f['properties']['id']: f['properties'] for f in network['features']}
    tx_set = {key for key,p in assets.items() if p['layer'] == 'distribution_transformer'}
    require(len(rows) == len(ratings) and tx_set == set(ratings) == {r['transformer_id'] for r in service_rows},
            f'{feeder}: scheduled, rendered and connected transformers disagree')
    secondary_assets = [p for p in assets.values() if p['layer'] in
                        {'secondary_span','secondary_junction','service_pole','service_drop','service_point'}]
    require(all(p.get('transformer_id') in tx_set for p in secondary_assets),
            f'{feeder}: secondary network contains an unassigned asset')
    for tx, row in ratings.items():
        p = assets[tx]
        kva = float(row['nameplate_kva'])
        units, per_unit = int(row['unit_count']), float(row['unit_kva'])
        require(kva == p['nameplate_kva'] and kva >= float(row['required_nameplate_kva']) > 0
                and units == p['unit_count'] and per_unit == p['unit_kva']
                and math.isclose(units * per_unit, kva) and p['sizing_record'] == schedule.name,
                f'{tx}: nameplate or unit schedule disagrees')
        volts = {k: int(row[k]) for k in ('secondary_voltage_ll_v','secondary_voltage_ln_v',
                                          'secondary_phases','secondary_wires')}
        volts['secondary_connection'] = row['secondary_connection']
        require(all(p[k] == value for k,value in volts.items()), f'{tx}: secondary winding disagreement')
        phases = volts['secondary_phases']
        single = phases == 1
        ratio = 2 if single else math.sqrt(3)
        require(phases in (1,3) and p['secondary_wires'] == (3 if single else 4)
                and p['secondary_connection'] == ('split_phase_center_tapped' if single else 'grounded_wye')
                and abs(p['secondary_voltage_ll_v'] - ratio*p['secondary_voltage_ln_v']) < 1.1
                and p['primary_supply_phases'] == phases, f'{tx}: inconsistent phase or voltage convention')
        ll = network['primary_nominal_kv_ll']
        require(ll == float(row['primary_circuit_nominal_kv_ll']) == p['primary_circuit_nominal_kv_ll']
                and p['primary_supply_basis'] == ('line_to_neutral' if single else 'line_to_line')
                and p['primary_supply_nominal_kv'] == (round(ll/math.sqrt(3),2) if single else ll),
                f'{tx}: inconsistent primary supply')
        if p['mounting'] == 'pole':
            require(units == phases and p['equipment_configuration'] ==
                    ('single_phase_pole_transformer' if single else 'three_phase_pole_bank'),
                    f'{tx}: invalid pole-mounted bank')
        else:
            require(p['mounting'] == 'ground_pad' and not single and units == 1 and
                    p['equipment_configuration'] == 'three_phase_padmounted_transformer',
                    f'{tx}: invalid pad unit')
        served = [s for s in service_rows if s['transformer_id'] == tx]
        require(len(served) == int(row['customer_count']) and {s['meter_id'] for s in served} ==
                set(row['meter_ids'].split('|')) and {s['customer_id'] for s in served} ==
                set(row['customer_ids'].split('|')), f'{tx}: sized loads differ from released group')
        for p in secondary_assets:
            if p['transformer_id'] == tx:
                require(all(p[k] == value for k,value in volts.items()), f"{p['id']}: secondary voltage disagrees")
        for service in served:
            require(float(service['transformer_nameplate_kva']) == kva and
                    all(service[k] == str(value) for k,value in volts.items()),
                    f"{service['customer_id']}: service schedule disagrees")
            if phases == 3:
                for field in ('primary_span_ids','primary_cable_ids'):
                    require(all(assets[e].get('circuit_phases') == 3
                                for e in service.get(field,'').split('|') if e),
                            f'{tx}: missing three-phase primary supply')
            port_pairs = assets[service['service_point_id']].get('ev_port_phase_pairs', [])
            if service['customer_id'] == 'SYN-EV01':
                require(len(port_pairs) == 4 and set(port_pairs) <= {'AB','BC','CA'} and
                        port_pairs == row['ev_port_phase_pairs'].split('|'), f'{tx}: invalid EV port phase pairs')
            else:
                require(not port_pairs, f'{tx}: unexpected EV port assignments')
    if mill_loads:
        tx, = tx_set
        physical = [p for p in assets.values() if p['layer'] in {'customer_circuit','customer_switchgear','customer_load'}]
        for p in [*mill_loads, *physical]:
            require(p['transformer_id'] == tx and int(p['upstream_service_voltage_ll_v']) ==
                    assets[tx]['secondary_voltage_ll_v'] and int(p['upstream_service_phases']) == 3 and
                    'secondary_wires' not in p, 'Mill internal path disagrees with its utility supply')
