"""Construct the compact radial network consumed by minute_power_flow.cpp."""
import argparse
import csv
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent


def table(name):
    with (HERE / name).open(newline='', encoding='utf-8-sig') as stream:
        return list(csv.DictReader(stream))


def electrical_parameters(row, vll):
    va = 1000 * float(row['rated_kva'])
    r = float(row['rated_load_loss_w']) / va
    z = float(row['impedance_pct']) / 100
    core_w = float(row['no_load_loss_w'])
    core_va = va * float(row['excitation_current_pct']) / 100
    return r * vll**2 / va, math.sqrt(z*z-r*r) * vll**2 / va, core_w, math.sqrt(core_va**2-core_w**2), va


def write_config(output, rating_spec=None):
    services = table('F1 service connections.csv') + table('F2 service connections.csv')
    ratings = {r['transformer_id']: r for r in table('service-transformer-ratings.csv')}
    parameters = {r['transformer_id']: r for r in table('transformer-electrical-parameters.csv')}
    phase = json.loads((HERE/'feeder-conductor-summary.json').read_text())['phase_assignment']
    design = json.loads((HERE/'West Hydro transformer sizing.json').read_text())['electrical_design']
    control = json.loads((HERE/'transformer-flow-summary.json').read_text())['voltage_control']
    feeder_voltages = set(design['feeder_nominal_kv_ll'].values())
    if len(feeder_voltages) != 1:
        raise ValueError('The two feeders must share one nominal station bus voltage')
    vll = feeder_voltages.pop() * 1000
    meter_index = {r['meter_id']: i for i,r in enumerate(services)}
    bank_ids = sorted(ratings)
    bank_index = {ident: i for i,ident in enumerate(bank_ids)}
    # Series segments carrying exactly the same downstream currents form one
    # impedance. The transformed tree preserves both voltage drops and I²R.
    branches = {}
    conductors = table('feeder-conductors.csv')
    branch_keys = {}
    for r in conductors:
        meters = frozenset(meter_index[x] for x in r['downstream_meter_ids'].split('|') if x)
        if not meters:
            continue
        primary = r['layer'].startswith('primary')
        bank = -1 if primary else bank_index[services[min(meters)]['transformer_id']]
        if not primary and any(bank_index[services[m]['transformer_id']] != bank for m in meters):
            raise ValueError('Secondary conductor serves more than one bank')
        key = (bank, int(r['feeder_id'][1:]) - 1, meters)
        branch_keys[r['segment_id']] = key
        impedance = branches.setdefault(key, [0.] * 4)
        scale = float(r['electrical_length_m']) / (1000 * int(r['parallel_sets']))
        for n, col in enumerate(('phase_r_ohm_km', 'phase_x_ohm_km', 'neutral_r_ohm_km', 'neutral_x_ohm_km')):
            impedance[n] += scale * float(r[col])
    order = sorted(branches, key=lambda k: (k[0], k[1], -len(k[2]), min(k[2])))
    nodes = []
    for n, (bank, feeder, members) in enumerate(order):
        ancestors = [j for j, (b, f, m) in enumerate(order) if (b, f)==(bank, feeder) and m > members]
        if any(not (order[i][2] >= order[j][2] or order[j][2] >= order[i][2])
               for i in ancestors for j in ancestors):
            raise ValueError('Nonradial route')
        parent = max(ancestors, default=-1)
        if parent >= n:
            raise ValueError('Route order must be parent before child')
        nodes.append((parent, bank, feeder, *branches[order[n]]))
    def last(bank, meter):
        return max(j for j, (b, _, m) in enumerate(order) if b==bank and meter in m)
    banks, customers = [], []
    for bank, ident in enumerate(bank_ids):
        r = ratings[ident]
        ll = float(r['secondary_voltage_ll_v'])
        meter = meter_index[r['meter_ids'].split('|')[0]]
        root = last(-1, meter)
        if any(last(-1, meter_index[m]) != root for m in r['meter_ids'].split('|')):
            raise ValueError(f'{ident}: inconsistent primary routes')
        banks.append((int(r['feeder_id'][1:])-1, 'ABC'.find(phase[ident]) if ident in phase else -1,
                      root, ll, *electrical_parameters(parameters[ident], ll)))
    for i, r in enumerate(services):
        bank = bank_index[r['transformer_id']]
        pf = float(ratings[r['transformer_id']]['import_power_factor'])
        customers.append((bank, last(bank, i), int(r['customer_id']=='SYN-EV01'), math.tan(math.acos(pf))))
    header = [(len(nodes), sum(k[0]==-1 for k in order), len(banks), len(customers)),
              (vll, control['step_pct'], control['setpoint_v_on_120_base'], control['half_band_v'],
               control['minimum_tap'], control['maximum_tap'], *electrical_parameters(parameters['SUB01-T1'],vll))]
    with output.open('w') as stream:
        for row in header + nodes + banks + customers:
            print(*row, file=stream)
    if rating_spec:
        branch_index = {key: i for i, key in enumerate(order)}
        with rating_spec.open('w') as stream:
            for row in conductors:
                key = row['segment_id']
                nsets = int(row['parallel_sets'])
                print(key, 'conductor', branch_index.get(branch_keys.get(key), -1),
                      nsets * float(row['ampacity_per_set_a']),
                      nsets * float(row['neutral_ampacity_per_set_a']), file=stream)
            for i, ident in enumerate(bank_ids):
                row = ratings[ident]
                current = 1000 * float(row['nameplate_kva']) / float(row['secondary_voltage_ll_v'])
                if int(row['secondary_phases']) == 3:
                    current /= math.sqrt(3)
                print(ident, 'service_transformer', i, current, 0, file=stream)
            station_current = 1000 * float(parameters['SUB01-T1']['rated_kva']) / (math.sqrt(3) * vll)
            print('SUB01-T1', 'station_transformer', 0, station_current, 0, file=stream)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--rating-spec', type=Path)
    args = parser.parse_args()
    write_config(args.output, args.rating_spec)
