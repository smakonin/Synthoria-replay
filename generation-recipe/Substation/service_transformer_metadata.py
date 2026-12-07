"""Join the published service-transformer sizing schedule to the unduplicated feeder topology."""
import csv
import math
from collections import defaultdict
from pathlib import Path

SCHEDULE = Path(__file__).with_name('service-transformer-ratings.csv')
VOLTAGE_FIELDS = ('secondary_voltage_ll_v', 'secondary_voltage_ln_v',
                  'secondary_phases', 'secondary_wires', 'secondary_connection')


def apply_service_ratings(feeder, features, services, mill_loads=()):
    """Apply ratings only after geometry has determined which meters share each transformer."""
    with SCHEDULE.open(encoding='utf-8-sig', newline='') as stream:
        schedule = [r for r in csv.DictReader(stream) if r['feeder_id'] == feeder]
    assets = {f['properties']['id']: f['properties'] for f in features}
    transformers = {k for k, p in assets.items() if p['layer'] == 'distribution_transformer'}
    members = defaultdict(list)
    for service in services:
        members[service['transformer_id']].append(service)
    ids = {r['transformer_id'] for r in schedule}
    if len(ids) != len(schedule) or ids != transformers or ids != set(members):
        raise ValueError(f'{feeder}: sizing schedule and mapped transformer IDs disagree')

    secondary = {}
    for row in schedule:
        tx = row['transformer_id']
        asset = assets[tx]
        served = members[tx]
        if (set(row['customer_ids'].split('|')) != {r['customer_id'] for r in served}
                or set(row['meter_ids'].split('|')) != {r['meter_id'] for r in served}
                or int(row['customer_count']) != len(served)
                or float(row['primary_circuit_nominal_kv_ll']) != asset['primary_circuit_nominal_kv_ll']):
            raise ValueError(f'{tx}: sizing schedule must use the mapped primary and metered loads')

        volts = {k: int(row[k]) for k in VOLTAGE_FIELDS[:-1]}
        volts['secondary_connection'] = row['secondary_connection']
        secondary[tx] = volts
        kva = float(row['nameplate_kva'])
        phases = volts['secondary_phases']
        nominal = asset['primary_circuit_nominal_kv_ll']
        if not math.isfinite(kva) or kva <= 0 or phases not in (1, 3):
            raise ValueError(f'{tx}: invalid service transformer rating')
        # The feeder's L-L voltage differs from the voltage applied to one single-phase can.
        single_phase = phases == 1
        asset.update(**volts, nameplate_kva=kva, sizing_record=SCHEDULE.name,
                     primary_supply_basis='line_to_neutral' if single_phase else 'line_to_line',
                     primary_supply_nominal_kv=round(nominal / math.sqrt(3), 2) if single_phase else nominal,
                     primary_supply_phases=phases)
        asset['unit_count'] = int(row['unit_count'])
        asset['unit_kva'] = float(row['unit_kva'])
        if not math.isclose(asset['unit_count'] * asset['unit_kva'], kva):
            raise ValueError(f'{tx}: unit ratings do not sum to the bank rating')
        if asset['mounting'] == 'pole':
            asset['equipment_configuration'] = ('single_phase_pole_transformer' if single_phase
                                                 else 'three_phase_pole_bank')
        else:
            asset['equipment_configuration'] = 'three_phase_padmounted_transformer'

        for service in served:
            service.update(transformer_nameplate_kva=kva, **volts)
            if row['ev_port_phase_pairs']:
                assets[service['service_point_id']]['ev_port_phase_pairs'] = row['ev_port_phase_pairs'].split('|')
            if phases == 3:
                for field in ('primary_span_ids', 'primary_cable_ids'):
                    for conductor in filter(None, service.get(field, '').split('|')):
                        assets[conductor]['circuit_phases'] = 3

    for p in assets.values():
        if p['layer'] in ('secondary_span', 'secondary_junction', 'service_pole', 'service_drop', 'service_point'):
            p.update(secondary[p['transformer_id']])

    if mill_loads:
        # Both internal circuits are behind one meter. No motor nameplate, controller
        # output voltage, or internal neutral conductor is specified by the utility service.
        tx = services[0]['transformer_id']
        supply = dict(transformer_id=tx, upstream_service_voltage_ll_v=secondary[tx]['secondary_voltage_ll_v'],
                      upstream_service_phases=secondary[tx]['secondary_phases'])
        for p in assets.values():
            if p['layer'] in ('customer_switchgear', 'customer_circuit', 'customer_load'):
                p.update(supply)
        for load in mill_loads:
            load.update(supply)
