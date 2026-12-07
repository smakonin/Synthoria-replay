"""Independent validation of the promoted stratified household utility run.

The reference below does not import the production thermal engine, its helpers
or the pilot binding. It checks actual saved outputs and replays selected full
days from saved node/burner checkpoints using independent NumPy equations.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import time

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RUN = ROOT / '.private/stratified-utilities-run'
OLD = ROOT / '.private/township-utilities-run'
N = 1096 * 1440
CP = 4186.0  # J/(L K), matching the explicit unit-density scenario assumption.
LOCAL = timezone(timedelta(hours=-8))
ORIGIN = datetime(2015, 1, 1, tzinfo=LOCAL)
HOMES = [f'SYN-H{i:02}' for i in range(1, 57)]
THERMAL_FIELDS = ['outlet_start_C', 'outlet_end_C', 'sensor_start_C', 'mean_tank_start_C',
    'delivered40_mean_C', 'delivered40_min_C', 'miss40_duration_min', 'material40_duration_min', 'deficit40_L_K',
    'delivered30_mean_C', 'delivered30_min_C', 'miss30_duration_min', 'material30_duration_min', 'deficit30_L_K',
    'dhw_gas_GJ', 'tank_draw_L', 'standby_kJ', 'draw_heat_kJ', 'stored_change_kJ', 'balance_residual_kJ',
    'mean_tank_end_C', 'burner_fraction', 'mixed40_tank_L', 'mixed30_tank_L', 'outlet_mean_C', 'sensor_end_C',
    'burner_at_start', 'burner_at_end', 'mean_tank_min_C', 'mean_tank_max_C', 'outlet_min_C', 'outlet_max_C']
ALIASES = {'tank_start_C': 'mean_tank_start_C', 'tank_end_C': 'mean_tank_end_C',
    'delivered40_C': 'delivered40_mean_C', 'delivered30_C': 'delivered30_mean_C',
    'tank_standby_kJ': 'standby_kJ', 'tank_draw_heat_kJ': 'draw_heat_kJ',
    'tank_storage_change_kJ': 'stored_change_kJ', 'tank_balance_residual_kJ': 'balance_residual_kJ'}
SPACE_FIELDS = ['boiler_gas_GJ', 'furnace_gas_GJ', 'fireplace_gas_GJ', 'space_heating_gas_GJ',
    'boiler_useful_heat_kJ', 'furnace_useful_heat_kJ', 'fireplace_useful_heat_kJ', 'space_heating_useful_heat_kJ',
    'cooking_gas_GJ']
REQUEST_FIELDS = ['cold_L', 'warm40_L', 'washer30_L', 'direct_tank_L', 'domestic_L']
SUM_FIELDS = ['total_gas_GJ', 'space_heating_gas_GJ', 'boiler_gas_GJ', 'furnace_gas_GJ', 'fireplace_gas_GJ',
    'dhw_gas_GJ', 'cooking_gas_GJ', 'space_heating_useful_heat_kJ', 'boiler_useful_heat_kJ',
    'furnace_useful_heat_kJ', 'fireplace_useful_heat_kJ', 'tank_draw_L', 'mixed40_tank_L', 'mixed30_tank_L',
    'standby_kJ', 'draw_heat_kJ', 'stored_change_kJ', 'miss40_duration_min', 'material40_duration_min',
    'miss30_duration_min', 'material30_duration_min', 'deficit40_L_K', 'deficit30_L_K']
LEGACY_WATER_PROOF = RUN / 'input-cache/pre-upgrade/household-water-independent-validation.json'


def sha(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def load_npz(path):
    with np.load(path) as archive:
        return {name: archive[name] for name in archive.files}


def close(actual, expected, *, atol=1e-9, rtol=2e-12):
    np.testing.assert_allclose(actual, expected, atol=atol, rtol=rtol, equal_nan=True)


def clock(minute):
    value = ORIGIN + timedelta(minutes=float(minute))
    return {'timestamp_utc': value.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z'),
            'datetime_local': value.isoformat(sep=' ')}


def conservative_mix(temperature):
    """Independent equal-cell pool-adjacent-violators, bottom to top."""
    if np.all(temperature[:-1] <= temperature[1:]):
        return temperature
    blocks = []
    for value in temperature:
        blocks.append([1, float(value)])
        while len(blocks) > 1 and blocks[-2][1] / blocks[-2][0] > blocks[-1][1] / blocks[-1][0]:
            right = blocks.pop()
            blocks[-1][0] += right[0]
            blocks[-1][1] += right[1]
    result = np.empty_like(temperature)
    offset = 0
    for count, total in blocks:
        result[offset:offset + count] = total / count
        offset += count
    return result


def reference_geometry(parameters):
    p = parameters
    nodes = int(p['nodes'])
    diameter = (4 * p['capacity_L'] / 1000 / (math.pi * p['aspect_ratio'])) ** (1 / 3)
    height = diameter * p['aspect_ratio']
    area = math.pi * diameter ** 2 / 4
    side = math.pi * diameter * height
    node_ua = np.full(nodes, p['ua_W_K'] * side / nodes / (side + 2 * area))
    node_ua[0] += p['ua_W_K'] * area / (side + 2 * area)
    node_ua[-1] += p['ua_W_K'] * area / (side + 2 * area)
    edges = np.arange(nodes + 1) / nodes
    overlaps = np.maximum(0., np.minimum(edges[1:], p['heated_fraction']) - edges[:-1])
    heat_weights = (1 - p['flue_fraction']) * overlaps / p['heated_fraction'] + p['flue_fraction'] / nodes
    conductance = p['conductivity_W_m_K'] * area / (height / nodes) if nodes > 1 else 0.
    assert np.isclose(node_ua.sum(), p['ua_W_K'], rtol=1e-13)
    assert np.isclose(heat_weights.sum(), 1., rtol=1e-13)
    return {'ua': node_ua, 'heat_weights': heat_weights, 'conductance': conductance,
            'node_heat_capacity_J_K': CP * p['capacity_L'] / nodes,
            'centers': (np.arange(nodes) + .5) / nodes,
            'jet_nodes': int(round(p['jet_fraction'] * nodes)),
            'burner_input_W': p['rated_BTU_h'] * 1055.05585262 / 3600}


def reference_minute(parameters, geometry, initial, initial_burner, q40, q30, direct, air, inlet):
    """Reimplement advection, control, losses, heat and mixing for one minute."""
    p, g = parameters, geometry
    temperature = np.array(initial, dtype=float, copy=True)
    burner = bool(initial_burner)
    dt = 60 / int(p['substeps'])
    minute_fraction = dt / 60
    sensor = lambda state: float(np.interp(p['sensor_fraction'], g['centers'], state))
    result = {'outlet_start_C': float(temperature[-1]), 'sensor_start_C': sensor(temperature),
        'mean_tank_start_C': float(temperature.mean()), 'dhw_gas_GJ': 0., 'tank_draw_L': 0.,
        'mixed40_tank_L': 0., 'mixed30_tank_L': 0., 'standby_kJ': 0., 'draw_heat_kJ': 0.,
        'stored_change_kJ': 0., 'balance_residual_kJ': 0., 'burner_fraction': 0.,
        'delivered40_mean_C': 0., 'delivered40_min_C': float('inf'),
        'delivered30_mean_C': 0., 'delivered30_min_C': float('inf'),
        'direct_tank_delivered_mean_C': 0.,
        'outlet_mean_C': 0., 'burner_at_start': False, 'burner_at_end': False,
        'mean_tank_min_C': float(temperature.mean()), 'mean_tank_max_C': float(temperature.mean()),
        'outlet_min_C': float(temperature[-1]), 'outlet_max_C': float(temperature[-1]),
        'miss40_duration_min': 0., 'material40_duration_min': 0., 'deficit40_L_K': 0.,
        'miss30_duration_min': 0., 'material30_duration_min': 0., 'deficit30_L_K': 0.}
    burner_states = []
    max_residual = 0.
    max_diagonal = 0.
    minimum_node, maximum_node = float(temperature.min()), float(temperature.max())
    for _ in range(int(p['substeps'])):
        sensed, top = sensor(temperature), float(temperature[-1])
        if sensed <= 55:
            burner = True
        elif sensed >= 60:
            burner = False
        burner_states.append(burner)
        if len(burner_states) == 1:
            result['burner_at_start'] = burner
        result['burner_at_end'] = burner
        result['outlet_mean_C'] += top * minute_fraction
        f40 = 0. if top == inlet else min(1., max(0., (40 - inlet) / (top - inlet)))
        f30 = 0. if top == inlet else min(1., max(0., (30 - inlet) / (top - inlet)))
        delivered40 = f40 * top + (1 - f40) * inlet
        delivered30 = f30 * top + (1 - f30) * inlet
        flow = (q40 * f40 + q30 * f30 + direct) / 60
        gas = g['burner_input_W'] * dt if burner else 0.
        loss = g['ua'] * (temperature - air) * dt
        conduction = np.zeros(len(temperature))
        transfer = g['conductance'] * (temperature[1:] - temperature[:-1]) * dt
        conduction[:-1] += transfer
        conduction[1:] -= transfer
        advection = CP * flow * dt * (np.r_[inlet, temperature[:-1]] - temperature)
        next_temperature = temperature + (p['eta'] * gas * g['heat_weights'] - loss + conduction + advection) / g['node_heat_capacity_J_K']
        neighbor_count = np.full(len(temperature), 2.)
        neighbor_count[0] -= 1
        neighbor_count[-1] -= 1
        diagonal = (CP * flow + g['ua'] + neighbor_count * g['conductance']) * dt / g['node_heat_capacity_J_K']
        assert diagonal.max() <= 1 + 1e-12
        max_diagonal = max(max_diagonal, float(diagonal.max()))
        if flow > 0 and g['jet_nodes'] > 1:
            next_temperature[:g['jet_nodes']] = next_temperature[:g['jet_nodes']].mean()
        next_temperature = conservative_mix(next_temperature)
        draw_heat = CP * flow * dt * (top - inlet)
        stored = g['node_heat_capacity_J_K'] * (next_temperature.sum() - temperature.sum())
        residual = stored - (p['eta'] * gas - loss.sum() - draw_heat)
        max_residual = max(max_residual, abs(float(residual)))
        result['dhw_gas_GJ'] += gas / 1e9
        result['tank_draw_L'] += flow * dt
        result['mixed40_tank_L'] += q40 * f40 * minute_fraction
        result['mixed30_tank_L'] += q30 * f30 * minute_fraction
        result['standby_kJ'] += float(loss.sum()) / 1000
        result['draw_heat_kJ'] += draw_heat / 1000
        result['stored_change_kJ'] += float(stored) / 1000
        result['balance_residual_kJ'] += float(residual) / 1000
        result['burner_fraction'] += int(burner) * minute_fraction
        if direct > 0:
            result['direct_tank_delivered_mean_C'] += top * minute_fraction
        for target, request, delivered, material in [(40, q40, delivered40, 39.5), (30, q30, delivered30, 29.5)]:
            if request <= 0:
                continue
            result[f'delivered{target}_mean_C'] += delivered * minute_fraction
            result[f'delivered{target}_min_C'] = min(result[f'delivered{target}_min_C'], delivered)
            if delivered < target - 1e-9:
                result[f'miss{target}_duration_min'] += minute_fraction
                result[f'deficit{target}_L_K'] += request * minute_fraction * (target - delivered)
            if delivered < material:
                result[f'material{target}_duration_min'] += minute_fraction
        temperature = next_temperature
        result['mean_tank_min_C'] = min(result['mean_tank_min_C'], float(temperature.mean()))
        result['mean_tank_max_C'] = max(result['mean_tank_max_C'], float(temperature.mean()))
        result['outlet_min_C'] = min(result['outlet_min_C'], float(temperature[-1]))
        result['outlet_max_C'] = max(result['outlet_max_C'], float(temperature[-1]))
        minimum_node = min(minimum_node, float(temperature.min()))
        maximum_node = max(maximum_node, float(temperature.max()))
    result.update(outlet_end_C=float(temperature[-1]), sensor_end_C=sensor(temperature),
        mean_tank_end_C=float(temperature.mean()))
    for target, request in [(40, q40), (30, q30)]:
        if request <= 0:
            result[f'delivered{target}_mean_C'] = np.nan
            result[f'delivered{target}_min_C'] = np.nan
    if direct <= 0:
        result['direct_tank_delivered_mean_C'] = np.nan
    return temperature, burner, result, {'max_substep_heat_residual_J': max_residual,
        'max_diagonal_factor': max_diagonal, 'minimum_node_C': minimum_node,
        'maximum_node_C': maximum_node, 'burner_states': np.asarray(burner_states, dtype=bool)}


def independent_shower_service(home_id, delivery, inlet, ledger):
    """Rebuild event-integrated sensible heat and temperatures from the ledger."""
    events = []
    with Path(ledger).open() as f:
        for row in csv.DictReader(f):
            if row['fixture'] != 'shower':
                continue
            assert row['boundary_censored'] == 'False'
            start = float(row['start_minute_from_origin'])
            duration = float(row['running_duration_minutes'])
            end = start + duration
            volume = float(row['requested_volume_L'])
            indices = np.arange(math.floor(start), math.ceil(end - 1e-10))
            parts = volume / duration * np.maximum(0., np.minimum(indices + 1, end) - np.maximum(indices, start))
            close(parts.sum(), float(row['volume_in_release_L']), atol=1e-7)
            temperatures, cold = delivery[indices], inlet[indices]
            assert np.isfinite(temperatures).all() and (cold < 40).all()
            requested = float(sum(v * 4.186 * (40 - t) for v, t in zip(parts, cold)))
            deficit = float(sum(v * 4.186 * (40 - t) for v, t in zip(parts, temperatures) if 40 - t > 1e-9))
            events.append({'event_id': row['event_id'], 'requested_L': volume,
                'requested_sensible_heat_kJ': requested, 'unmet_requested_sensible_heat_kJ': deficit,
                'thermal_service_fraction': max(0., min(1., 1 - deficit / requested)),
                'mean_delivered_C': float(np.dot(parts, temperatures) / parts.sum()),
                'minimum_delivered_C': float(temperatures.min())})
    assert events
    poor = sum(row['thermal_service_fraction'] < .95 - 1e-12 for row in events)
    below35 = sum(row['mean_delivered_C'] < 35 - 1e-9 for row in events)
    below30 = sum(row['mean_delivered_C'] < 30 - 1e-9 for row in events)
    good = 1 - poor / len(events)
    return {'home_id': home_id, 'scheduled_shower_events': len(events),
        'showers_receiving_less_than95percent_requested_heat': poor,
        'fraction_showers_receiving_at_least95percent_requested_heat': good,
        'showers_with_volume_weighted_mean_below35C': below35,
        'showers_with_volume_weighted_mean_below30C': below30,
        'minimum_volume_weighted_whole_shower_delivered_C': min(row['mean_delivered_C'] for row in events),
        'maximum_event_requested_heat_deficit_fraction': 1 - min(row['thermal_service_fraction'] for row in events),
        'passes_recommended_99of95_and_no_mean_below35C': good >= .99 - 1e-12 and below35 == 0,
        'all_showers_requested_heat_kWh': sum(row['requested_sensible_heat_kJ'] for row in events) / 3600,
        'all_showers_unmet_requested_heat_kWh': sum(row['unmet_requested_sensible_heat_kJ'] for row in events) / 3600}


def production_minute_checks(home, arrays, requests, source, parameters, checkpoints, fire):
    a, w, s, p = arrays, requests, source, parameters
    assert p['nodes'] == 40 and p['substeps'] == 24 and p['eta'] == .78
    assert p['sensor_fraction'] == .3 and p['heated_fraction'] == .2 and p['jet_fraction'] == .2
    assert p['flue_fraction'] == 0 and p['aspect_ratio'] == 2.5 and p['conductivity_W_m_K'] == .6
    assert all(value.shape == (N,) for value in a.values())
    for name in THERMAL_FIELDS:
        if name not in ['delivered40_mean_C', 'delivered40_min_C', 'delivered30_mean_C', 'delivered30_min_C']:
            assert np.isfinite(a[name]).all(), (home, name)
    for start, end in [('mean_tank_start_C', 'mean_tank_end_C'), ('outlet_start_C', 'outlet_end_C'), ('sensor_start_C', 'sensor_end_C')]:
        assert a[start][0] == 60 and np.array_equal(a[start][1:], a[end][:-1]), (home, 'state continuity', start)
    close(a['mixed40_tank_L'] + a['mixed30_tank_L'] + w['direct_tank_L'], a['tank_draw_L'], atol=1e-10)
    for target, request in [(40, 'warm40_L'), (30, 'washer30_L')]:
        assert (a[f'mixed{target}_tank_L'] >= 0).all()
        assert (a[f'mixed{target}_tank_L'] <= w[request] + 1e-10).all()
    assert (a['tank_draw_L'] >= 0).all() and (a['tank_draw_L'] <= w['domestic_L'] + 1e-9).all()
    expected_storage = p['capacity_L'] * 4.186 * (a['mean_tank_end_C'] - a['mean_tank_start_C'])
    close(a['stored_change_kJ'], expected_storage, atol=1e-7)
    residual = expected_storage - (p['eta'] * a['dhw_gas_GJ'] * 1e6 - a['standby_kJ'] - a['draw_heat_kJ'])
    assert np.max(np.abs(residual)) < 1e-7, (home, 'minute first-law balance')
    close(a['balance_residual_kJ'], residual, atol=1e-7)
    positive40, positive30 = w['warm40_L'] > 0, w['washer30_L'] > 0
    fixture_heat = np.zeros(N)
    for target, request, positive in [(40, 'warm40_L', positive40), (30, 'washer30_L', positive30)]:
        mean = a[f'delivered{target}_mean_C']; minimum = a[f'delivered{target}_min_C']
        duration = a[f'miss{target}_duration_min']; material = a[f'material{target}_duration_min']
        deficit = a[f'deficit{target}_L_K']
        assert np.isnan(mean[~positive]).all() and np.isnan(minimum[~positive]).all()
        assert np.isfinite(mean[positive]).all() and np.isfinite(minimum[positive]).all()
        assert (minimum[positive] <= mean[positive] + 1e-10).all()
        assert (mean[positive] <= target + 1e-10).all()
        assert ((duration >= -1e-12) & (duration <= 1 + 1e-12)).all()
        assert ((material >= -1e-12) & (material <= duration + 1e-12)).all()
        close(duration * 24, np.rint(duration * 24), atol=1e-10, rtol=0)
        close(material * 24, np.rint(material * 24), atol=1e-10, rtol=0)
        assert not duration[~positive].any() and not material[~positive].any() and not deficit[~positive].any()
        assert np.array_equal(duration > 0, positive & (minimum < target - 1e-9))
        assert np.array_equal(material > 0, positive & (minimum < target - .5))
        expected_deficit = np.where(positive, w[request] * np.maximum(target - np.nan_to_num(mean, nan=target), 0), 0)
        close(deficit, expected_deficit, atol=1e-7)
        fixture_heat[positive] += 4.186 * w[request][positive] * (mean[positive] - s['inlet_C'][positive])
    direct = w['direct_tank_L'] > 0
    fixture_heat[direct] += 4.186 * w['direct_tank_L'][direct] * (a['outlet_mean_C'][direct] - s['inlet_C'][direct])
    close(a['draw_heat_kJ'], fixture_heat, atol=1e-7)
    assert fire.shape == (N, 24) and np.isin(fire, [0, 1]).all()
    close(a['burner_fraction'], fire.mean(axis=1), atol=1e-12, rtol=0)
    assert np.array_equal(a['burner_at_start'].astype(bool), fire[:, 0].astype(bool))
    assert np.array_equal(a['burner_at_end'].astype(bool), fire[:, -1].astype(bool))
    prior = np.r_[False, fire[:-1, -1].astype(bool)]
    sensed = a['sensor_start_C']
    expected_on = np.where(sensed <= 55, True, np.where(sensed >= 60, False, prior))
    assert np.array_equal(fire[:, 0].astype(bool), expected_on), (home, 'minute-start hysteresis')
    expected_fuel = fire.sum(axis=1) * (2.5 * p['rated_BTU_h'] * 1055.05585262 / 3600 / 1e9)
    close(a['dhw_gas_GJ'], expected_fuel, atol=1e-15)
    for name in ['mean_tank', 'outlet']:
        low, high = a[name + '_min_C'], a[name + '_max_C']
        for edge in ['start', 'end']:
            assert (low <= a[f'{name}_{edge}_C'] + 1e-10).all()
            assert (high >= a[f'{name}_{edge}_C'] - 1e-10).all()
    idx = checkpoints['minute_indices']; nodes = checkpoints['nodes_C']; states = checkpoints['burner_on']
    assert np.array_equal(idx, np.arange(0, N + 1, 1440)) and nodes.shape == (1097, 40)
    assert np.isfinite(nodes).all() and (np.diff(nodes, axis=1) >= -1e-10).all()
    assert np.array_equal(nodes[0], np.full(40, 60.)) and states[0] == 0
    assert np.array_equal(checkpoints['initial_nodes_C'], nodes[0])
    assert np.array_equal(checkpoints['final_nodes_C'], nodes[-1])
    centers = (np.arange(40) + .5) / 40
    sensor = np.array([np.interp(.3, centers, row) for row in nodes])
    close(nodes[:-1].mean(axis=1), a['mean_tank_start_C'][idx[:-1]], atol=1e-10)
    close(nodes[1:].mean(axis=1), a['mean_tank_end_C'][idx[1:] - 1], atol=1e-10)
    assert np.array_equal(nodes[:-1, -1], a['outlet_start_C'][idx[:-1]])
    assert np.array_equal(nodes[1:, -1], a['outlet_end_C'][idx[1:] - 1])
    close(sensor[:-1], a['sensor_start_C'][idx[:-1]], atol=1e-10)
    close(sensor[1:], a['sensor_end_C'][idx[1:] - 1], atol=1e-10)
    assert np.array_equal(states[1:].astype(bool), fire[idx[1:] - 1, -1].astype(bool))
    whole_storage = p['capacity_L'] * 4.186 * (nodes[-1].mean() - 60)
    whole_residual = whole_storage - (p['eta'] * a['dhw_gas_GJ'].sum() * 1e6 - a['standby_kJ'].sum() - a['draw_heat_kJ'].sum())
    assert abs(whole_residual) < .01, (home, 'whole-window balance', whole_residual)
    return {'maximum_independent_minute_heat_residual_kJ': float(np.max(np.abs(residual))),
        'independent_whole_window_heat_residual_kJ': float(whole_residual),
        'maximum_fixture_outlet_enthalpy_difference_kJ': float(np.max(np.abs(a['draw_heat_kJ'] - fixture_heat))),
        'all_minute_volume_and_delivery_identities': True, 'all_minute_and_year_state_continuity': True,
        'all_saved_burner_substeps_integrate_to_fuel': True, 'minute_start_hysteresis_from_prior_state': True,
        'all_daily_full_node_checkpoint_boundaries_match': True}


def replay_selected_days(home, arrays, requests, source, parameters, checkpoints, fire):
    a, w, s, p = arrays, requests, source, parameters
    # Day zero verifies initialization; the second day targets actual service
    # depletion, or maximum water-heater throughput when every target is met.
    if np.any(a['miss40_duration_min'] > 0):
        selected = int(np.nanargmin(a['delivered40_min_C'])) // 1440
        reason = 'day of minimum actual requested40 substep delivery'
    else:
        selected = int(np.argmax(a['tank_draw_L'].reshape(1096, 1440).sum(axis=1)))
        reason = 'day of maximum water-heater withdrawal when no40 target is missed'
    days = sorted({0, selected})
    geometry = reference_geometry(p)
    reports = []
    for day in days:
        temperature = checkpoints['nodes_C'][day].copy()
        burner = bool(checkpoints['burner_on'][day])
        max_errors = {field: 0. for field in THERMAL_FIELDS}
        max_step_residual = 0.
        for minute in range(day * 1440, (day + 1) * 1440):
            temperature, burner, reference, detail = reference_minute(p, geometry, temperature, burner,
                w['warm40_L'][minute], w['washer30_L'][minute], w['direct_tank_L'][minute],
                s['indoor_C'][minute], s['inlet_C'][minute])
            for field in THERMAL_FIELDS:
                expected, actual = reference[field], a[field][minute]
                if np.isnan(expected):
                    assert np.isnan(actual), (home, day, minute, field)
                else:
                    error = abs(float(actual) - float(expected))
                    max_errors[field] = max(max_errors[field], error)
                    assert error < 1e-6, (home, day, minute, field, actual, expected)
            assert np.array_equal(detail['burner_states'], fire[minute].astype(bool)), (home, minute, 'substep controls')
            max_step_residual = max(max_step_residual, detail['max_substep_heat_residual_J'])
        close(temperature, checkpoints['nodes_C'][day + 1], atol=1e-7)
        assert burner == bool(checkpoints['burner_on'][day + 1])
        reports.append({**clock(day * 1440), 'day_index': day, 'minutes': 1440,
            'selection': 'initialization day' if day == 0 else reason,
            'maximum_field_differences': max_errors,
            'maximum_independent_substep_heat_residual_J': max_step_residual,
            'final_nodes_match_next_saved_checkpoint': True, 'all_actual_substep_burner_states_match': True})
    return reports


def check_aggregate_exports(home, folder, arrays, fire, parameters, checkpoints,
                            *, historical_reference=True):
    a = arrays
    dates = pd.date_range('2015-01-01', periods=1096, freq='D', tz='Etc/GMT+8')
    daily = pd.read_csv(folder / 'gas-daily.csv')
    assert len(daily) == 1096 and (daily.home_id == home).all()
    assert list(daily.columns[:2]) == ['timestamp_utc', 'datetime_local']
    assert np.array_equal(daily.timestamp_utc, dates.tz_convert('UTC').strftime('%Y-%m-%dT%H:%M:%SZ'))
    assert np.array_equal(daily.datetime_local, dates.strftime('%Y-%m-%d %H:%M:%S-08:00'))
    column_map = {name: next((alias for alias, value in ALIASES.items() if value == name), name) for name in SUM_FIELDS}
    for name, column in column_map.items():
        close(daily[column], a[name].reshape(1096, 1440).sum(axis=1), atol=1e-8)
    flag_map = {
        'warm40_any_substep_missed_minutes': a['miss40_duration_min'] > 0,
        'warm40_mean_target_missed_minutes': (a['warm40_L'] > 0) & (a['delivered40_mean_C'] < 40 - 1e-9),
        'warm40_material_any_substep_minutes': a['material40_duration_min'] > 0,
        'washer30_any_substep_missed_minutes': a['miss30_duration_min'] > 0,
        'washer30_mean_target_missed_minutes': (a['washer30_L'] > 0) & (a['delivered30_mean_C'] < 30 - 1e-9),
        'washer30_material_any_substep_minutes': a['material30_duration_min'] > 0,
        'tank_minute_draw_above_nominal_volume_minutes': a['tank_draw_L'] > parameters['capacity_L'],
        'requested40_minutes': a['warm40_L'] > 0, 'requested30_minutes': a['washer30_L'] > 0}
    for column, mask in flag_map.items():
        assert np.array_equal(daily[column], mask.reshape(1096, 1440).sum(axis=1))
    close(daily.deficit40_kWh, daily.deficit40_L_K * 4.186 / 3600, atol=1e-10)
    close(daily.deficit30_kWh, daily.deficit30_L_K * 4.186 / 3600, atol=1e-10)
    for start, end in [('mean_tank_start_C', 'mean_tank_end_C'), ('outlet_start_C', 'outlet_end_C'), ('sensor_start_C', 'sensor_end_C')]:
        close(daily[start], a[start][::1440], atol=1e-10)
        close(daily[end], a[end][1439::1440], atol=1e-10)
    annual = pd.read_csv(folder / 'gas-annual-summary.csv')
    assert annual.year.tolist() == [2015, 2016, 2017]
    assert list(annual.columns[:2]) == ['timestamp_utc', 'datetime_local']
    for row in annual.to_dict('records'):
        selected = daily.date_local.str.startswith(str(row['year']))
        assert row['timestamp_utc'] == f'{row["year"]}-01-01T08:00:00Z'
        assert row['datetime_local'] == f'{row["year"]}-01-01 00:00:00-08:00'
        for column in [*column_map.values(), *flag_map, 'deficit40_kWh', 'deficit30_kWh']:
            close(row[column], daily.loc[selected, column].sum(), atol=1e-8)
    nodes = pd.read_csv(folder / 'water-heater-node-checkpoints.csv')
    assert len(nodes) == 1097 and list(nodes.columns[:2]) == ['timestamp_utc', 'datetime_local']
    assert np.array_equal(nodes.minute_index, checkpoints['minute_indices'])
    close(nodes[[f'node{i:02d}_C' for i in range(40)]].to_numpy(), checkpoints['nodes_C'], atol=1e-10)
    assert np.array_equal(nodes.burner_state, checkpoints['burner_on'].astype(bool))
    for row in nodes.to_dict('records'):
        expected = clock(row['minute_index'])
        assert row['timestamp_utc'] == expected['timestamp_utc'] and row['datetime_local'] == expected['datetime_local']
    events = pd.read_csv(folder / 'gas-events.csv')
    assert events.event_id.is_unique and (events.home_id == home).all()
    assert list(events.columns[:2]) == ['timestamp_utc', 'datetime_local']
    origin = np.datetime64('2015-01-01T08:00:00', 'ns')
    def event_seconds(values):
        return (pd.to_datetime(values, utc=True, format='ISO8601').dt.tz_localize(None).to_numpy() - origin) / np.timedelta64(1, 's')
    starts, ends = event_seconds(events.timestamp_utc), event_seconds(events.end_utc_exclusive)
    close(events.duration_seconds, ends - starts, atol=1e-7)
    close(event_seconds(events.datetime_local), starts, atol=0, rtol=0)
    close(event_seconds(events.end_local_exclusive), ends, atol=0, rtol=0)
    flattened = fire.reshape(-1).astype(bool)
    edges = np.flatnonzero(np.diff(np.r_[False, flattened, False].astype(np.int8)))
    dhw = events.end_use == 'dhw-burner'
    close(starts[dhw], edges[::2] * 2.5, atol=0, rtol=0)
    close(ends[dhw], edges[1::2] * 2.5, atol=0, rtol=0)
    close(events.loc[dhw, 'fuel_GJ'], (edges[1::2] - edges[::2]) * 2.5 * parameters['rated_BTU_h'] * 1055.05585262 / 3600 / 1e9, atol=1e-13)
    for end_use, field in [('dhw-burner', 'dhw_gas_GJ'), ('cooking', 'cooking_gas_GJ'), ('boiler', 'boiler_gas_GJ'), ('furnace', 'furnace_gas_GJ'), ('fireplace', 'fireplace_gas_GJ')]:
        close(events.loc[events.end_use == end_use, 'fuel_GJ'].sum(), a[field].sum(), atol=1e-8)
    if historical_reference:
        old_events = pd.read_csv(OLD / 'homes' / home / 'gas-events.csv')
        for end_use in ['cooking', 'boiler', 'furnace', 'fireplace']:
            old_rows = old_events.loc[old_events.end_use == end_use].sort_values('event_id')
            new_rows = events.loc[events.end_use == end_use].sort_values('event_id')
            assert np.array_equal(old_rows.event_id, new_rows.event_id), (home, end_use, 'preserved event IDs')
            assert np.array_equal(old_rows.activity_id.fillna(''), new_rows.activity_id.fillna(''))
            close(event_seconds(old_rows.timestamp_utc), event_seconds(new_rows.timestamp_utc), atol=0, rtol=0)
            close(event_seconds(old_rows.end_utc_exclusive), event_seconds(new_rows.end_utc_exclusive), atol=0, rtol=0)
            close(old_rows.fuel_GJ, new_rows.fuel_GJ, atol=1e-12)
    else:
        # Changed native histories need a new ledger reconstruction, not equality
        # to unrelated historical events. Minute fuel has already been checked
        # independently against declared native heat and assigned efficiencies.
        assert set(events.end_use) <= {'cooking', 'boiler', 'furnace', 'fireplace', 'dhw-burner'}
        for end_use in ['boiler', 'furnace', 'fireplace']:
            fuel = a[end_use + '_gas_GJ']
            edge = np.flatnonzero(np.diff(np.r_[False, fuel > 0, False].astype(np.int8)))
            lo, hi = edge[::2], edge[1::2]
            rows = events.loc[events.end_use == end_use]
            assert rows.event_id.tolist() == [f'{home}-{end_use}-{i}' for i in lo]
            assert (rows.activity_id.fillna('') == '').all()
            close(event_seconds(rows.timestamp_utc), lo * 60, atol=0, rtol=0)
            close(event_seconds(rows.end_utc_exclusive), hi * 60, atol=0, rtol=0)
            close(rows.fuel_GJ, [fuel[i:j].sum() for i, j in zip(lo, hi)], atol=1e-12)
            assert np.array_equal(rows.right_boundary_censored, hi == N)
        meals = json.loads((ROOT / f'.private/native-household-run/H{int(home[-2:]):02}/{home}/meals.json').read_text())
        expected = []
        for source_index, meal in enumerate(meals):
            if not meal.get('range_on') or meal['start'] >= N:
                continue
            lo, hi = max(0, meal['start']), min(N, meal['end'])
            fuel = a['cooking_gas_GJ'][lo:hi].sum()
            if fuel > 0:
                activity = f"{home}-meal-{meal['kind']}-{meal['start']}"
                expected.append((lo, hi, fuel, activity, source_index, meal['end'] > N))
        rows = events.loc[events.end_use == 'cooking']
        assert rows.event_id.tolist() == [r[3] + '-gas-range' for r in expected]
        assert rows.activity_id.tolist() == [r[3] for r in expected]
        close(event_seconds(rows.timestamp_utc), [r[0] * 60 for r in expected], atol=0, rtol=0)
        close(event_seconds(rows.end_utc_exclusive), [r[1] * 60 for r in expected], atol=0, rtol=0)
        close(rows.fuel_GJ, [r[2] for r in expected], atol=1e-12)
        assert np.array_equal(rows.source_index, [r[4] for r in expected])
        assert np.array_equal(rows.right_boundary_censored, [r[5] for r in expected])
    return {'daily_annual_and_checkpoint_csv_readback': True, 'actual_substep_burner_ledger_reconstructed': True,
        'unchanged_space_and_cooking_event_ids_intervals_and_fuel': historical_reference,
        'native_space_and_cooking_event_ids_intervals_and_fuel_reconstructed': not historical_reference,
        'gas_event_rows': len(events),
        'dhw_burner_event_rows': int(dhw.sum())}


def delivery_metrics(home, arrays):
    a = arrays
    result = {'home_id': home}
    for target, request in [(40, 'warm40_L'), (30, 'washer30_L')]:
        positive = a[request] > 0
        any_miss = a[f'miss{target}_duration_min'] > 0
        mean = a[f'delivered{target}_mean_C']; minimum = a[f'delivered{target}_min_C']
        result.update({f'positive_{target}C_request_home_minutes': int(positive.sum()),
            f'missed_{target}C_any_substep_home_minutes': int(any_miss.sum()),
            f'missed_{target}C_fractional_duration_minutes': float(a[f'miss{target}_duration_min'].sum()),
            f'material_{target}C_any_substep_home_minutes': int((a[f'material{target}_duration_min'] > 0).sum()),
            f'material_{target}C_fractional_duration_minutes': float(a[f'material{target}_duration_min'].sum()),
            f'mean_{target}C_target_missed_home_minutes': int((positive & (mean < target - 1e-9)).sum()),
            f'minimum_{target}C_substep_delivery_C': float(minimum[positive].min()) if positive.any() else None,
            f'minimum_{target}C_minute_mean_delivery_C': float(mean[positive].min()) if positive.any() else None,
            f'unmet_requested_{target}C_sensible_heat_kWh': float(a[f'deficit{target}_L_K'].sum()) * 4.186 / 3600})
    positive = a['warm40_L'] > 0
    result['below35C_any_substep_home_minutes'] = int((positive & (a['delivered40_min_C'] < 35)).sum())
    result['below30C_any_substep_home_minutes'] = int((positive & (a['delivered40_min_C'] < 30)).sum())
    return result


def audit_home(home, run_root=RUN, legacy_water_proof=LEGACY_WATER_PROOF, gas_root=None,
               *, fresh_water_proof=None):
    started = time.monotonic()
    water_folder, cache = run_root / 'homes' / home, run_root / 'input-cache'
    folder = Path(gas_root) / home if gas_root else water_folder
    if gas_root is None:
        assert (folder / 'run-complete.json').exists(), (home, 'production is incomplete')
    else:
        assert (folder / 'gas-validation.json').exists() and (folder / 'gas-provenance.json').exists()
    record = json.loads((cache / 'records.json').read_text())[home]
    old_record = json.loads((OLD / 'input-cache/records.json').read_text())[home]
    h = record['values']
    diagnostics = json.loads((folder / 'gas-validation.json').read_text())
    provenance = json.loads((folder / 'gas-provenance.json').read_text())
    parameters = provenance['thermal_parameters']
    assert diagnostics['rows'] == N and diagnostics['tank_parameters'] == parameters
    expected_upgrades = {'SYN-H01': 25, 'SYN-H19': 25, 'SYN-H30': 25, 'SYN-H47': 25,
                         'SYN-H09': 50, 'SYN-H28': 50, 'SYN-H39': 50, 'SYN-H49': 50}
    original_capacity = float(old_record['values']['Confirmed hot water tank capacity (L)'])
    expected_capacity = original_capacity + expected_upgrades.get(home, 0)
    assert parameters['capacity_L'] == expected_capacity == h['Confirmed hot water tank capacity (L)']
    assert parameters['rated_BTU_h'] == old_record['values']['Confirmed water heater burner input (BTU/h)'] == h['Confirmed water heater burner input (BTU/h)']
    expected_ua = old_record['values']['Confirmed tank standby heat-loss coefficient (W/K)'] * (expected_capacity / original_capacity) ** (2 / 3)
    close(parameters['ua_W_K'], expected_ua, atol=1e-12)
    for filename, key in [('stratified_gas.py', 'code_sha256'), ('production-stratified-thermal.c', 'engine_sha256'), ('production_stratified_tank.py', 'binding_sha256')]:
        assert sha(HERE / filename) == provenance[key], (home, filename, 'code differs from production receipt')
    paths = {'gas_results': folder / 'gas-results.npz', 'source': cache / (home + '-gas-source.npz'),
        'water_requests': water_folder / 'water-request-minute.npz', 'water_events': water_folder / 'water-events.csv',
        'checkpoints': folder / 'gas-tank-checkpoints.npz', 'burner_substeps': folder / 'gas-burner-substeps.npz'}
    before = {key: sha(path) for key, path in paths.items()}
    assert before['source'] == provenance['source_npz_sha256']
    assert before['water_requests'] == provenance['water_request_sha256']
    water_proof_path = Path(fresh_water_proof or legacy_water_proof)
    prior_water = json.loads(water_proof_path.read_text())
    if fresh_water_proof:
        assert prior_water['frozen_records_sha256'] == sha(cache / 'records.json')
        assert prior_water['checker_sha256'] == sha(HERE / 'check_township_water.py')
    else:
        assert before['source'] == sha(OLD / 'input-cache' / (home + '-gas-source.npz'))
        assert before['water_requests'] == sha(OLD / 'homes' / home / 'water-request-minute.npz')
    water_home = next(row for row in prior_water['homes'] if row['home_id'] == home)
    assert prior_water['all_pass'] and water_home['request_npz_sha256'] == before['water_requests']
    assert water_home['ledger_sha256'] == before['water_events']
    unchanged_water = []
    if not fresh_water_proof:
        assert before['water_events'] == sha(OLD / 'homes' / home / 'water-events.csv')
        for name in ['water-daily.csv', 'water-generation.json', 'water-inputs.json', 'shower-trials.csv', 'toilet-trials.csv', 'bath-trials.csv']:
            previous = OLD / 'homes' / home / name
            if previous.exists():
                assert sha(water_folder / name) == sha(previous), (home, name)
                unchanged_water.append(name)
    with np.load(paths['water_requests']) as z:
        requests = {name: z[name] for name in REQUEST_FIELDS}
    with np.load(paths['source']) as z:
        source = {name: z[name] for name in ['indoor_C', 'inlet_C', 'gas_heat_delivered_W', 'gas_range_input_W', 'primary_gas_aux_W', 'supplemental_boiler_pump_W']}
    names = list(dict.fromkeys(THERMAL_FIELDS + SPACE_FIELDS + REQUEST_FIELDS + ['total_gas_GJ', 'indoor_C', 'inlet_C']))
    with np.load(paths['gas_results']) as z:
        a = {name: z[name] for name in names}
        for alias, target in ALIASES.items():
            assert np.array_equal(z[alias], a[target], equal_nan=True), (home, 'compatibility alias', alias)
        for name in REQUEST_FIELDS:
            assert np.array_equal(a[name], requests[name]), (home, name)
        for name in ['indoor_C', 'inlet_C']:
            assert np.array_equal(a[name], source[name]), (home, name)
        expected_flags = {'tank_burner_on': a['burner_fraction'] > 0,
            'warm40_target_missed': a['miss40_duration_min'] > 0, 'washer30_target_missed': a['miss30_duration_min'] > 0,
            'warm40_mean_target_missed': (requests['warm40_L'] > 0) & (a['delivered40_mean_C'] < 40 - 1e-9),
            'washer30_mean_target_missed': (requests['washer30_L'] > 0) & (a['delivered30_mean_C'] < 30 - 1e-9),
            'warm40_material_shortfall': a['material40_duration_min'] > 0,
            'washer30_material_shortfall': a['material30_duration_min'] > 0,
            'tank_draw_over_capacity': a['tank_draw_L'] > parameters['capacity_L']}
        for name, expected in expected_flags.items():
            assert np.array_equal(z[name], expected), (home, name)
        close(z['direct_tank_delivered_C'], np.where(requests['direct_tank_L'] > 0, a['outlet_mean_C'], np.nan), atol=0, rtol=0)
    if not fresh_water_proof:
        with np.load(OLD / 'homes' / home / 'gas-results.npz') as old:
            for name in SPACE_FIELDS:
                assert np.array_equal(a[name], old[name]), (home, 'unchanged space/cooking array', name)
    coefficient = {'Basic': 1.8, 'Standard': 1.2, 'Upgraded': .8}[h['Insulation / envelope']]
    capacity = float(h['Floor area (m²)']) * coefficient * 48
    furnace = (source['primary_gas_aux_W'] == 300) * capacity
    boiler = (source['primary_gas_aux_W'] == 50) * capacity + (source['supplemental_boiler_pump_W'] == 50) * capacity * .25
    fireplace = source['gas_heat_delivered_W'] - boiler - furnace
    assert fireplace.min() >= -2e-6
    fireplace[np.abs(fireplace) < 2e-6] = 0
    assignment = provenance['heating_assignment']['gas_efficiency_HHV']
    for name, useful_W in [('boiler', boiler), ('furnace', furnace), ('fireplace', fireplace)]:
        close(a[name + '_useful_heat_kJ'], useful_W * .06, atol=2e-7)
        if assignment[name] is None:
            assert not useful_W.any() and not a[name + '_gas_GJ'].any()
        else:
            close(a[name + '_gas_GJ'], useful_W * .06 / assignment[name] / 1e6, atol=1e-15)
    close(a['space_heating_useful_heat_kJ'], source['gas_heat_delivered_W'] * .06, atol=2e-7)
    close(a['cooking_gas_GJ'], source['gas_range_input_W'] * .06 / 1e6, atol=1e-15)
    close(a['space_heating_gas_GJ'], a['boiler_gas_GJ'] + a['furnace_gas_GJ'] + a['fireplace_gas_GJ'], atol=1e-15)
    close(a['total_gas_GJ'], a['space_heating_gas_GJ'] + a['dhw_gas_GJ'] + a['cooking_gas_GJ'], atol=1e-15)
    close(requests['domestic_L'], sum(requests[name] for name in REQUEST_FIELDS[:4]), atol=1e-10)
    close(requests['domestic_L'].sum(), water_home['domestic_L'], atol=1e-7)
    checkpoints = load_npz(paths['checkpoints'])
    packed = load_npz(paths['burner_substeps'])
    assert np.array_equal(packed['shape'], [N, 24]) and packed['step_seconds'] == 2.5
    fire = np.unpackbits(packed['packed_on'], bitorder='little', count=N * 24).reshape(N, 24)
    checks = production_minute_checks(home, a, requests, source, parameters, checkpoints, fire)
    replays = replay_selected_days(home, a, requests, source, parameters, checkpoints, fire)
    aggregate_checks = check_aggregate_exports(home, folder, a, fire, parameters, checkpoints,
                                               historical_reference=not bool(fresh_water_proof))
    service = independent_shower_service(home, a['delivered40_mean_C'], source['inlet_C'], paths['water_events'])
    assert service['passes_recommended_99of95_and_no_mean_below35C'], (home, 'approved service criterion failed')
    delivery = delivery_metrics(home, a)
    assert delivery['missed_40C_any_substep_home_minutes'] == diagnostics['warm40_any_substep_missed_minutes']
    assert delivery['mean_40C_target_missed_home_minutes'] == diagnostics['warm40_mean_target_missed_minutes']
    assert delivery['missed_30C_any_substep_home_minutes'] == diagnostics['washer30_any_substep_missed_minutes']
    after = {key: sha(path) for key, path in paths.items()}
    assert before == after, (home, 'production validation changed or raced inputs')
    water_evidence = {'independent_home': water_home,
                     'independent_proof_sha256': sha(water_proof_path)}
    if fresh_water_proof:
        water_evidence.update(regenerated_requests_and_event_ledger_independently_reconstructed=True,
                              unchanged_requests_and_event_ledger_match_previous_independent_reconstruction=False)
    else:
        water_evidence.update(unchanged_requests_and_event_ledger_match_previous_independent_reconstruction=True,
                              unchanged_additional_water_files=unchanged_water,
                              previous_independent_home=water_home)
    report = {'home_id': home, 'minute_rows': N, 'tank_parameters': parameters,
        'all_checks_pass': True, 'checks': checks, 'aggregate_readback_checks': aggregate_checks,
        'independent_selected_complete_day_replays': replays, 'shower_service': service, 'delivery_targets': delivery,
        'domestic_water_L': float(requests['domestic_L'].sum()), 'tank_withdrawal_L': float(a['tank_draw_L'].sum()),
        'total_gas_GJ': float(a['total_gas_GJ'].sum()), 'space_heating_gas_GJ': float(a['space_heating_gas_GJ'].sum()),
        'DHW_gas_GJ': float(a['dhw_gas_GJ'].sum()), 'cooking_gas_GJ': float(a['cooking_gas_GJ'].sum()),
        'source_sha256': after, 'water_proof': water_evidence,
        'source_space_cooking_requests_and_activity_ids_preserved': not bool(fresh_water_proof),
        'native_space_and_cooking_reconciled_to_declared_source': True,
        'H05_legacy_DHW_parity_required': False, 'runtime_seconds': time.monotonic() - started}
    (folder / 'gas-independent-validation.json').write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-root', type=Path, default=RUN)
    parser.add_argument('--homes', nargs='*')
    parser.add_argument('--gas-root', type=Path, help='Explicit completed smoke-output folders; source/water stay in run-root')
    parser.add_argument('--wait-for-ready', action='store_true', help='Audit homes as atomic completion receipts become available')
    parser.add_argument('--legacy-water-proof', type=Path, default=LEGACY_WATER_PROOF)
    parser.add_argument('--fresh-water-proof', type=Path,
                        help='Independent check_township_water receipt for regenerated inputs; replaces historical equality assertions only')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--delivery-summary', type=Path)
    parser.add_argument('--water-proof', type=Path)
    args = parser.parse_args()
    started = time.monotonic()
    homes = args.homes or HOMES
    results = []
    for home in homes:
        if args.wait_for_ready and args.gas_root is None:
            deadline = time.monotonic() + 1800
            receipt = args.run_root / 'homes' / home / 'run-complete.json'
            while not receipt.exists():
                assert time.monotonic() < deadline, (home, 'production completion timeout')
                time.sleep(2)
        result = audit_home(home, args.run_root, args.legacy_water_proof, args.gas_root,
                            fresh_water_proof=args.fresh_water_proof)
        results.append(result)
        print(json.dumps({'home_id': home, 'seconds': result['runtime_seconds'],
            'any_substep_missed40_minutes': result['delivery_targets']['missed_40C_any_substep_home_minutes'],
            'mean_missed40_minutes': result['delivery_targets']['mean_40C_target_missed_home_minutes'],
            'selected_replayed_days': len(result['independent_selected_complete_day_replays'])}), flush=True)
    report = {'all_checks_pass': True, 'home_count': len(results), 'home_ids': homes, 'minutes_per_home': N,
        'household_minutes': N * len(results), 'production_model': 'central40 equal-volume nodes,2.5-second control/integration',
        'checker_sha256': sha(Path(__file__)), 'frozen_records_sha256': sha(args.run_root / 'input-cache/records.json'),
        'previous_water_proof_sha256': None if args.fresh_water_proof else sha(args.legacy_water_proof),
        'fresh_water_proof_sha256': sha(args.fresh_water_proof) if args.fresh_water_proof else None,
        'independent_replayed_complete_days': sum(len(r['independent_selected_complete_day_replays']) for r in results),
        'independent_replayed_production_minutes': 1440 * sum(len(r['independent_selected_complete_day_replays']) for r in results),
        'validation_scope': ['Every saved minute: gas/source/request boundaries, storage/fixture-outlet heat identities, continuity, fuel/substep-state integrals and delivery bounds/flags.',
            'Every saved midnight: full40-node state, sensor/outlet/mean/burner boundary readback and stable vertical ordering.',
            'Selected complete actual days at each home: independent NumPy advection/conduction/UA/heating/jet/inversion/hysteresis replay, compared to all32 saved minute diagnostics and all2.5-second burner states.',
            'Every saved shower: independent fractional-volume sensible-heat service and whole-event temperatures from the preserved ledger.',
            ('Water requests/events: regenerated artifacts match the supplied independent fixture reconstruction hashes; production tank withdrawals are independently checked as a subset and in outlet enthalpy identities.' if args.fresh_water_proof else
             'Water requests/events: actual production artifacts match the earlier independent fixture reconstruction byte-for-byte; production tank withdrawals are independently checked as a subset and in outlet enthalpy identities.')],
        'limits': ['The independent detailed replay covers selected actual complete days, not every production substep.',
            'Thermal implementation and accounting checks do not calibrate structural mixing/sensor assumptions or establish real appliance/occupant realism.',
            'Minute fixture rates are uniform within each minute; event scoring does not reconstruct within-minute fixture ordering.',
            'Declared upstream native electricity and indoor/HVAC histories are checked as inputs, without tank heat feedback; this checker does not generate electricity.'],
        'totals': {key: sum(r[key] for r in results) for key in ['domestic_water_L', 'tank_withdrawal_L', 'total_gas_GJ', 'space_heating_gas_GJ', 'DHW_gas_GJ', 'cooking_gas_GJ']},
        'homes': results, 'runtime_seconds': time.monotonic() - started}
    delivery_keys = [key for key in results[0]['delivery_targets'] if key != 'home_id']
    totals = {key: sum(r['delivery_targets'][key] for r in results) for key in delivery_keys if not key.startswith('minimum_')}
    for key in delivery_keys:
        if key.startswith('minimum_'):
            available = [r['delivery_targets'][key] for r in results if r['delivery_targets'][key] is not None]
            totals[key] = min(available) if available else None
    for target in [40, 30]:
        denom = totals[f'positive_{target}C_request_home_minutes']
        totals[f'any_substep_missed_{target}C_percent_of_positive_request_minutes'] = 100 * totals[f'missed_{target}C_any_substep_home_minutes'] / denom if denom else None
    summary = {'all_checks_pass': True, 'home_count': len(results), 'home_ids': homes, 'model': report['production_model'],
        'clock': 'UTC interval starts;fixed UTC-08:00 local;2015-2017',
        'definitions': {'denominator': 'Household-minutes with a positive requested40C or30C draw; concurrent fixtures count once. No inactive minutes enter delivery denominators.',
            'any_substep': 'A minute with one or more2.5s solver intervals below target minus1e-9C; this is not a complete minute of cooling.',
            'fractional_duration': 'Sum of actual2.5s below-target interval durations in minutes; target/material durations remain distinct.',
            'material': 'Below39.5C for40C requests or below29.5C for30C requests, reported descriptively rather than as a comfort standard.',
            'mean': 'Requested-volume-weighted minute delivery; mean-target flags differ from any-substep flags.',
            'minimum': 'Lowest solver-substep requested delivery, distinct from both minute means and whole-shower means.',
            'service': '>=99% of scheduled showers each receive>=95% requested sensible heat above actual inlet; no volume-weighted whole-shower mean below35C. Explicit project design preference.'},
        'totals': totals, 'affected40_homes': [r['home_id'] for r in results if r['delivery_targets']['missed_40C_any_substep_home_minutes']],
        'affected30_homes': [r['home_id'] for r in results if r['delivery_targets']['missed_30C_any_substep_home_minutes']],
        'all_homes_pass_selected_shower_service': all(r['shower_service']['passes_recommended_99of95_and_no_mean_below35C'] for r in results),
        'homes': [{'home_id': r['home_id'], **r['delivery_targets'], 'shower_service': r['shower_service']} for r in results],
        'checker_sha256': report['checker_sha256']}
    water = {'all_pass': True, 'all_checks_pass': True, 'home_count': len(results), 'home_ids': homes,
        'minute_intervals_per_home': N, 'home_minute_records': N * len(results),
        'totals': {key: sum(r['water_proof']['independent_home'][key] for r in results)
                   for key in ['event_rows', 'domestic_L', 'showers', 'baths', 'manual_dishwashing_events',
                               'manual_dishwashing_adult_non_diner_fallbacks', 'manual_dishwashing_cross_day_deferrals', 'censored_events']},
        'method': ('Regenerated request NPZs and event ledgers match the supplied independent full fixture/event reconstruction hashes. Tank withdrawals satisfy minute-volume and fixture-outlet enthalpy identities.' if args.fresh_water_proof else
                   'The original independent full fixture/event reconstruction is preserved. All current production request NPZs and event ledgers match its verified hashes; supplementary water ledgers also match the archived run. Actual new tank withdrawals satisfy minute-volume and fixture-outlet enthalpy identities.'),
        'previous_independent_proof_sha256': None if args.fresh_water_proof else sha(args.legacy_water_proof),
        'fresh_independent_proof_sha256': sha(args.fresh_water_proof) if args.fresh_water_proof else None,
        'checker_sha256': report['checker_sha256'],
        'homes': [{'home_id': r['home_id'], **r['water_proof'],
                   'request_npz_sha256': r['source_sha256']['water_requests'], 'ledger_sha256': r['source_sha256']['water_events'],
                   'new_tank_withdrawal_L': r['tank_withdrawal_L']} for r in results]}
    staging = args.run_root / 'release-staging'
    destinations = [(args.output or staging / 'household-gas-independent-validation.json', report),
        (args.delivery_summary or staging / 'household-water-delivery-target-summary.json', summary),
        (args.water_proof or staging / 'household-water-independent-validation.json', water)]
    for path, value in destinations:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    print(json.dumps({'all_checks_pass': True, 'homes': len(results), 'totals': report['totals'],
        'delivery_totals': totals, 'runtime_seconds': report['runtime_seconds']}, indent=2), flush=True)


if __name__ == '__main__':
    main()
