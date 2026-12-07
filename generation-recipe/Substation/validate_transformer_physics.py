"""Check the new load flow against the ideal-transformer baseline and a local H01 solution."""
import argparse
from pathlib import Path

import numpy as np

from size_feeder_conductors import HERE, case_inputs, primary_assignment, read_network, table
from transformer_power_flow import TransformerNetwork


def solve_house_terminal(source, phase_z, neutral_z, active_kw, power_factor):
    """Solve a single centre-tapped house service using its two line-to-neutral voltages."""
    supply = source[:2] - source[3]
    power = 1000 * (active_kw + 1j * max(active_kw, 0) * np.tan(np.arccos(power_factor)))

    def residual(x):
        v = x[:2] + 1j * x[2:]
        if active_kw >= 0:
            i = np.conj(power * np.array([.6, .4]) / v)
        else:
            export_current = np.conj(power / (v[0] - v[1]))
            i = np.array([export_current, -export_current])
        # Both line voltages are measured against the displaced meter neutral.
        error = v + phase_z * i + neutral_z * i.sum() - supply
        return np.r_[error.real, error.imag]

    guess = np.r_[supply.real, supply.imag]
    # This local Newton solution uses four real KVL equations. The network solver
    # uses a backward/forward current sweep across all 59 meters.
    for _ in range(12):
        mismatch = residual(guess)
        if np.max(abs(mismatch)) < 1e-10:
            return guess[:2] + 1j * guess[2:]
        step = 1e-4
        jacobian = np.column_stack([(residual(guess + dx) - residual(guess - dx)) / (2 * step)
                                    for dx in step * np.eye(4)])
        guess -= np.linalg.solve(jacobian, mismatch)
    raise ValueError('H01 service-voltage equations did not converge')


def check(hue_dir):
    services, segments, voltages, _ = read_network()
    ratings, demand, ports, pf, _ = case_inputs(services, hue_dir)
    phases = primary_assignment(ratings)
    params = {r['transformer_id']: r for r in table(HERE / 'transformer-electrical-parameters.csv')}
    ideal_params = {k: dict(r, rated_load_loss_w=0, no_load_loss_w=0, impedance_pct=0,
                            excitation_current_pct=0) for k, r in params.items()}
    full = TransformerNetwork(services, segments, phases, voltages, params, 'SUB01-T1')
    ideal = TransformerNetwork(services, segments, phases, voltages, ideal_params, 'SUB01-T1')
    lines = {r['segment_id']: r for r in table(HERE / 'feeder-conductors.csv')}
    impedances = []
    for segment in segments:
        r = lines[segment['id']]
        scale = float(r['electrical_length_m']) / (1000 * int(r['parallel_sets']))
        z = [complex(float(r[f'{wire}_r_ohm_km']), float(r[f'{wire}_x_ohm_km'])) * scale
             for wire in ('phase', 'neutral')]
        impedances.append([z[0], z[0], z[0], z[1]])
    line_z = np.array(impedances)
    baseline = {r['meter_id']: r for r in table(HERE / 'meter-voltage-loss.csv')}
    actual = {(r['meter_id'], r['case']): r for r in table(HERE / 'transformer-meter-results.csv')}
    h = next(i for i, r in enumerate(services) if r['customer_id'] == 'SYN-H01')
    meter_id = services[h]['meter_id']
    bank_index = full.tx_ids.index(services[h]['transformer_id'])
    final_spans = full.incidence[:, h] & ~full.primary
    if not np.all(full.incidence[final_spans].sum(axis=1) == 1):
        raise ValueError('H01 secondary path has become shared')
    h01_z = line_z[final_spans].sum(axis=0)
    largest_ideal_error = 0.
    largest_house_error = 0.
    for case, kw in demand.items():
        reference = np.array([[float(baseline[r['meter_id']][f'{case}_meter_{kind}_v'])
                               for kind in ('ln_min', 'ln_max', 'll_min', 'll_max')] for r in services])
        bypass = ideal.solve(line_z, kw, pf, ports[case], 0.)
        largest_ideal_error = max(largest_ideal_error, np.max(abs(reference - bypass['values'])))
        h01_record = actual[meter_id, case]
        result = full.solve(line_z, kw, pf, ports[case], float(h01_record['station_boost_pct']))
        legs = solve_house_terminal(result['secondary'][bank_index], h01_z[0], h01_z[3], kw[h], pf[h])
        ll = abs(legs[0] - legs[1])
        measured = [float(h01_record[f'meter_{kind}_v']) for kind in ('ln_min','ln_max','ll_min','ll_max')]
        calculated = np.array([min(abs(legs)), max(abs(legs)), ll, ll])
        largest_house_error = max(largest_house_error, np.max(abs(calculated - measured)))
    if max(largest_ideal_error, largest_house_error) > 1e-4:
        raise ValueError(f'Voltage checks differ by {largest_ideal_error:g} / {largest_house_error:g} V')
    print(f'Ideal-transformer maximum difference for 59 meters and four cases: {largest_ideal_error:.8f} V')
    print(f'Independent H01 terminal solution across four cases: {largest_house_error:.8f} V')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hue-dir', required=True, type=Path)
    check(parser.parse_args().hue_dir)
