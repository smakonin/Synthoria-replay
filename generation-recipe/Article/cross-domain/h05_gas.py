"""Generate H05 gas and storage-water-heater records on the existing minute clock.

Run after h05_water.py. The native electricity archive supplies useful boiler
heat and gas-range input; no gas fuel is inferred from electric auxiliaries.
This is an H05 scenario extension, not population validation.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from boiler_config import ASSIGNMENT, load_boiler_assignment

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent / 'H05'
N = 1096 * 1440
START = np.datetime64('2015-01-01T08:00:00')
NATIVE = ROOT / '.private/native-household-run/H05/SYN-H05/minute.csv.gz'
INDOOR = ROOT / 'final_dataset/household-indoor-temperature-minute.csv'
INLET = ROOT / 'final_dataset/household-cold-water-inlet-daily.csv'
BTU_IT_TO_KJ = 1.05505585262
CP = 4.186  # kJ/(kg K), with the confirmed constant density 1 kg/L


def sha(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def clock_slice(start, stop):
    ticks = START + np.arange(start, stop) * np.timedelta64(1, 'm')
    utc = np.datetime_as_string(ticks, unit='s', timezone='UTC')
    local = np.char.add(np.char.replace(np.datetime_as_string(ticks - np.timedelta64(8, 'h'), unit='s'), 'T', ' '), '-08:00')
    return utc, local


def source_inputs(output=OUT):
    """Extract and verify the exact archived heating/range and public tank-air inputs."""
    output.mkdir(parents=True, exist_ok=True)
    source_hashes = {str(p.relative_to(ROOT)): sha(p) for p in (NATIVE, INDOOR, INLET)}
    cache = output / 'gas-source-inputs.npz'
    manifest = output / 'gas-source-inputs.json'
    if cache.exists() and manifest.exists() and json.loads(manifest.read_text())['source_sha256'] == source_hashes:
        with np.load(cache) as z:
            return {k: z[k] for k in z.files}, source_hashes
    fields = {'gas_heat_delivered_W': np.empty(N), 'gas_range_input_W': np.empty(N), 'native_indoor_C': np.empty(N)}
    pos = 0
    for frame in pd.read_csv(NATIVE, usecols=['timestamp_utc', 'datetime_local', 'gas_heat_delivered_W', 'gas_range_input_W', 'indoor_C'], chunksize=64000):
        end = pos + len(frame)
        utc, local = clock_slice(pos, end)
        actual = frame.timestamp_utc.str.replace(' ', 'T', regex=False).str.replace('+00:00', 'Z', regex=False).to_numpy()
        assert end <= N and np.array_equal(actual, utc)
        assert np.array_equal(frame.datetime_local.to_numpy(), local)
        for name in ['gas_heat_delivered_W', 'gas_range_input_W']:
            fields[name][pos:end] = frame[name]
        fields['native_indoor_C'][pos:end] = frame.indoor_C
        pos = end
    assert pos == N
    fields['indoor_C'] = np.empty(N)
    pos = 0
    for frame in pd.read_csv(INDOOR, usecols=['timestamp_utc', 'datetime_local', 'SYN-H05'], chunksize=64000):
        end = pos + len(frame)
        utc, local = clock_slice(pos, end)
        assert end <= N and np.array_equal(frame.timestamp_utc.to_numpy(), utc)
        assert np.array_equal(frame.datetime_local.to_numpy(), local)
        fields['indoor_C'][pos:end] = frame['SYN-H05']
        pos = end
    assert pos == N
    assert np.max(np.abs(fields['indoor_C'] - fields['native_indoor_C'])) <= .0000011
    del fields['native_indoor_C']
    inlet = pd.read_csv(INLET)
    assert len(inlet) == 1096
    utc, local = clock_slice(0, N)
    assert np.array_equal(inlet.timestamp_utc.to_numpy(), utc[::1440])
    assert np.array_equal(inlet.datetime_local.to_numpy(), local[::1440])
    fields['inlet_C'] = np.repeat(inlet.inlet_temperature_c.to_numpy(), 1440)
    assert all(np.isfinite(v).all() for v in fields.values())
    assert np.min(fields['gas_heat_delivered_W']) >= 0 and np.min(fields['gas_range_input_W']) >= 0
    # H05's existing range model is 3 kW gas input whenever its archived range is on.
    assert set(np.unique(fields['gas_range_input_W'])) <= {0., 3000.}
    np.savez_compressed(cache, **fields)
    manifest.write_text(json.dumps({'source_sha256': source_hashes, 'rows': N, 'public_temperature_matches_native_within_C': .0000011}, indent=2) + '\n')
    return fields, source_hashes


def mix(volume, target, tank, inlet):
    """Bounded mixing, including unreachable targets and equal supplies."""
    if volume <= 0:
        return 0., np.nan, False
    fraction = 0. if tank == inlet else min(1., max(0., (target - inlet) / (tank - inlet)))
    delivered = fraction * tank + (1 - fraction) * inlet
    missed = not min(tank, inlet) <= target <= max(tank, inlet)
    return volume * fraction, delivered, missed


def thermal_run(requests, indoor, inlet, *, capacity_L, rated_BTU_h, recovery_efficiency, ua_W_K):
    n = len(indoor)
    names = ['tank_start_C', 'tank_end_C', 'tank_draw_L', 'mixed40_tank_L', 'mixed30_tank_L',
             'delivered40_C', 'delivered30_C', 'direct_tank_delivered_C', 'tank_standby_kJ',
             'tank_draw_heat_kJ', 'tank_storage_change_kJ', 'tank_balance_residual_kJ', 'dhw_gas_GJ']
    out = {name: np.zeros(n) for name in names}
    for name in ['delivered40_C', 'delivered30_C', 'direct_tank_delivered_C']:
        out[name][:] = np.nan
    out.update(tank_burner_on=np.zeros(n, dtype=bool), warm40_target_missed=np.zeros(n, dtype=bool),
               washer30_target_missed=np.zeros(n, dtype=bool), tank_draw_over_capacity=np.zeros(n, dtype=bool))
    q40, q30, direct = [requests[k] for k in ['warm40_L', 'washer30_L', 'direct_tank_L']]
    current, burner = 60., False
    full_firing_kJ = rated_BTU_h / 60 * BTU_IT_TO_KJ
    mass_cp = capacity_L * CP
    for i in range(n):
        t = current
        if t <= 55:
            burner = True
        elif t >= 60:
            burner = False
        gas_kJ = full_firing_kJ if burner else 0.
        hot40, delivered40, missed40 = mix(q40[i], 40., t, inlet[i])
        hot30, delivered30, missed30 = mix(q30[i], 30., t, inlet[i])
        draw = hot40 + hot30 + direct[i]
        excess = draw > capacity_L
        # Do not accept a trajectory outside the confirmed once-per-minute model.
        if excess:
            raise ValueError(f'Tank withdrawal {draw} L exceeds {capacity_L} L at minute {i}')
        standby = ua_W_K * (t - indoor[i]) * 60 / 1000
        draw_heat = CP * draw * (t - inlet[i])
        change = recovery_efficiency * gas_kJ - standby - draw_heat
        current = t + change / mass_cp
        residual = mass_cp * (current - t) - (recovery_efficiency * gas_kJ - standby - draw_heat)
        for name, value in [('tank_start_C', t), ('tank_end_C', current), ('tank_draw_L', draw),
                            ('mixed40_tank_L', hot40), ('mixed30_tank_L', hot30),
                            ('delivered40_C', delivered40), ('delivered30_C', delivered30),
                            ('direct_tank_delivered_C', t if direct[i] > 0 else np.nan),
                            ('tank_standby_kJ', standby), ('tank_draw_heat_kJ', draw_heat),
                            ('tank_storage_change_kJ', mass_cp * (current - t)),
                            ('tank_balance_residual_kJ', residual), ('dhw_gas_GJ', gas_kJ / 1e6)]:
            out[name][i] = value
        out['tank_burner_on'][i] = burner
        out['warm40_target_missed'][i] = missed40
        out['washer30_target_missed'][i] = missed30
        out['tank_draw_over_capacity'][i] = excess
    assert np.array_equal(out['tank_start_C'][1:], out['tank_end_C'][:-1])
    assert np.max(np.abs(out['tank_balance_residual_kJ'])) < 1e-8
    return out


def unit_checks():
    assert mix(8., 40., 60., 10.) == (4.8, 40., False)
    assert mix(8., 40., 37., 10.) == (8., 37., True)
    assert mix(8., 40., 10., 10.) == (0., 10., True)
    assert mix(8., 40., 5., 45.) == (1., 40., False)
    assert mix(0., 40., 60., 10.)[0] == 0
    assert np.isclose(1000. * 60. / 1e9 / .8, .000075)
    request = {'warm40_L': np.array([0., 20., 0.]), 'washer30_L': np.zeros(3), 'direct_tank_L': np.zeros(3)}
    test = thermal_run(request, np.repeat(20., 3), np.repeat(10., 3), capacity_L=150., rated_BTU_h=40000., recovery_efficiency=.78, ua_W_K=3.7)
    assert test['tank_start_C'][0] == 60 and not test['tank_burner_on'][0]
    assert test['tank_end_C'][1] < test['tank_start_C'][1]


def write_minutes(output, out, requested):
    columns = ['boiler_gas_GJ', 'dhw_gas_GJ', 'cooking_gas_GJ', 'total_gas_GJ', 'boiler_useful_heat_kJ',
               'tank_start_C', 'tank_end_C', 'tank_burner_on', 'tank_draw_L', 'mixed40_tank_L', 'mixed30_tank_L',
               'delivered40_C', 'delivered30_C', 'direct_tank_delivered_C', 'warm40_target_missed',
               'washer30_target_missed', 'tank_draw_over_capacity', 'tank_standby_kJ', 'tank_draw_heat_kJ',
               'tank_storage_change_kJ', 'tank_balance_residual_kJ']
    path = output / 'gas-minute.csv'
    with path.open('w', newline='') as stream:
        for start in range(0, N, 64000):
            stop = min(start + 64000, N)
            utc, local = clock_slice(start, stop)
            frame = {'timestamp_utc': utc, 'datetime_local': local}
            frame.update({k: out[k][start:stop] for k in columns})
            # Full precision is retained in NPZ; 12 decimal places conserves GJ
            # well beyond billing cents while preserving usable temperature precision.
            pd.DataFrame(frame).to_csv(stream, index=False, header=start == 0, float_format='%.12f')
    return path


def write_events(output, out):
    events = []
    meals_path = ROOT / '.private/native-household-run/H05/SYN-H05/meals.json'
    meals = json.loads(meals_path.read_text())
    if isinstance(meals, dict):
        meals = meals.get('meals', meals.get('events'))
    utc, local = clock_slice(0, N + 1)
    for j, e in enumerate(meals):
        if not e.get('range_on') or e['start'] >= N:
            continue
        s, end = max(0, e['start']), min(N, e['end'])
        ident = f"SYN-H05-meal-{e['kind']}-{e['start']}"
        events.append({'timestamp_utc':utc[s], 'datetime_local':local[s], 'end_utc_exclusive':utc[end],
                       'end_local_exclusive':local[end], 'event_id':ident + '-gas-range', 'activity_id':ident,
                       'end_use':'cooking', 'fuel_GJ':float(out['cooking_gas_GJ'][s:end].sum()), 'source_index':j})
    for name, channel in [('boiler', 'boiler_gas_GJ'), ('dhw-burner', 'dhw_gas_GJ')]:
        active = out[channel] > 0
        edges = np.diff(np.r_[False, active, False].astype(np.int8))
        for s, end in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
            events.append({'timestamp_utc':utc[s], 'datetime_local':local[s], 'end_utc_exclusive':utc[end],
                           'end_local_exclusive':local[end], 'event_id':f'SYN-H05-{name}-{s}', 'activity_id':'',
                           'end_use':name, 'fuel_GJ':float(out[channel][s:end].sum()), 'source_index':''})
    frame = pd.DataFrame(events).sort_values(['timestamp_utc','event_id'])
    frame.to_csv(output / 'gas-events.csv', index=False, float_format='%.15g')
    for name, channel in [('cooking','cooking_gas_GJ'), ('boiler','boiler_gas_GJ'), ('dhw-burner','dhw_gas_GJ')]:
        assert np.isclose(frame.loc[frame.end_use == name, 'fuel_GJ'].sum(), out[channel].sum(), atol=1e-9)


def generate(output=OUT, boiler_efficiency=None, *, write_csv=True):
    assignment = load_boiler_assignment()
    assigned_efficiency = assignment['efficiency_HHV']
    if boiler_efficiency is None:
        boiler_efficiency = assigned_efficiency
    elif boiler_efficiency != assigned_efficiency:
        raise ValueError('Change boiler-assignment.json to select a new scenario; a CLI override must match the assignment.')
    if not 0 < boiler_efficiency <= 1:
        raise ValueError('Boiler fuel-to-heat efficiency must lie in (0,1].')
    unit_checks()
    output = Path(output)
    source, hashes = source_inputs(output)
    params_file = output / 'gas-confirmed-inputs.json'
    params = json.loads(params_file.read_text())
    assert params['Primary heating'] == 'Natural gas boiler' and params['Backup heating'] == 'None'
    assert params['Cooking fuel'] == 'Natural gas'
    assert params['Confirmed hot water tank capacity (L)'] == 150
    assert params['Confirmed water heater burner input (BTU/h)'] == 40000
    assert params['Confirmed water heater recovery efficiency'] == .78
    assert params['Confirmed water heater burner restart (°C)'] == 55
    assert params['Confirmed water heater storage setpoint (°C)'] == 60
    assert params['Confirmed tank standby heat-loss coefficient (W/K)'] == 3.7
    request_file = output / 'water-request-minute.npz'
    with np.load(request_file) as z:
        requests = {k: z[k] for k in z.files}
    for k in ['cold_L','warm40_L','washer30_L','direct_tank_L','domestic_L']:
        assert requests[k].shape == (N,) and np.isfinite(requests[k]).all() and (requests[k] >= 0).all()
    assert np.allclose(requests['domestic_L'], sum(requests[k] for k in ['cold_L','warm40_L','washer30_L','direct_tank_L']))
    out = thermal_run(requests, source['indoor_C'], source['inlet_C'], capacity_L=150., rated_BTU_h=40000., recovery_efficiency=.78, ua_W_K=3.7)
    out['boiler_useful_heat_kJ'] = source['gas_heat_delivered_W'] * 60. / 1000
    out['boiler_gas_GJ'] = out['boiler_useful_heat_kJ'] / boiler_efficiency / 1e6
    out['cooking_gas_GJ'] = source['gas_range_input_W'] * 60. / 1e9
    out['total_gas_GJ'] = out['boiler_gas_GJ'] + out['dhw_gas_GJ'] + out['cooking_gas_GJ']
    out['inlet_C'], out['indoor_C'] = source['inlet_C'], source['indoor_C']
    for k in ['domestic_L','cold_L','warm40_L','washer30_L','direct_tank_L']:
        out[k] = requests[k]
    np.savez_compressed(output / 'gas-results.npz', **out)
    if write_csv:
        write_minutes(output, out, requests)
    utc, local = clock_slice(0, N)
    daily = {'timestamp_utc':utc[::1440], 'datetime_local':local[::1440], 'date_local':np.char.substr(local[::1440],0,10) if hasattr(np.char,'substr') else [str(x)[:10] for x in local[::1440]]}
    for k in ['total_gas_GJ','boiler_gas_GJ','dhw_gas_GJ','cooking_gas_GJ','boiler_useful_heat_kJ','tank_draw_L','tank_standby_kJ','tank_draw_heat_kJ','tank_storage_change_kJ']:
        daily[k] = out[k].reshape(1096, 1440).sum(axis=1)
    daily['warm40_target_missed_minutes'] = out['warm40_target_missed'].reshape(1096,1440).sum(axis=1)
    daily['washer30_target_missed_minutes'] = out['washer30_target_missed'].reshape(1096,1440).sum(axis=1)
    daily_frame = pd.DataFrame(daily)
    daily_frame.to_csv(output / 'gas-daily.csv', index=False, float_format='%.15g')
    write_events(output, out)
    annual = []
    for year in [2015,2016,2017]:
        mask = np.array([str(s).startswith(str(year)) for s in daily['date_local']])
        record = {'timestamp_utc':f'{year}-01-01T08:00:00Z',
                  'datetime_local':f'{year}-01-01 00:00:00-08:00', 'year':year}
        record.update({k:float(daily_frame.loc[mask,k].sum()) for k in ['total_gas_GJ','boiler_gas_GJ','dhw_gas_GJ','cooking_gas_GJ','tank_draw_L']})
        for eta in assignment['sensitivity_efficiencies_HHV']:
            record[f'total_gas_GJ_at_boiler_efficiency_{eta:.2f}'] = float(daily_frame.loc[mask,'boiler_useful_heat_kJ'].sum() / 1e6 / eta + daily_frame.loc[mask,['dhw_gas_GJ','cooking_gas_GJ']].sum().sum())
        annual.append(record)
    pd.DataFrame(annual).to_csv(output / 'gas-annual-summary.csv',index=False,float_format='%.15g')
    example = daily_frame.loc[daily_frame.date_local == '2017-05-24'].iloc[0].to_dict()
    validation = {'rows':N,'days':1096,'clock':'UTC interval starts; fixed UTC-08:00 local time',
                  'tank_draw_over_capacity_minutes':int(out['tank_draw_over_capacity'].sum()),
                  'warm40_target_missed_minutes':int(out['warm40_target_missed'].sum()),
                  'washer30_target_missed_minutes':int(out['washer30_target_missed'].sum()),
                  'tank_temperature_min_C':float(min(out['tank_start_C'].min(),out['tank_end_C'].min())),
                  'tank_temperature_max_C':float(max(out['tank_start_C'].max(),out['tank_end_C'].max())),
                  'max_abs_tank_balance_residual_kJ':float(np.max(np.abs(out['tank_balance_residual_kJ']))),
                  'whole_run_tank_balance_residual_kJ':float(out['tank_storage_change_kJ'].sum() - (.78 * out['dhw_gas_GJ'].sum()*1e6 - out['tank_standby_kJ'].sum() - out['tank_draw_heat_kJ'].sum())),
                  'continuity_all_day_and_year_boundaries':bool(np.array_equal(out['tank_start_C'][1:],out['tank_end_C'][:-1])),
                  'boiler_efficiency_HHV_scenario':boiler_efficiency,
                  'boiler_assignment_status':assignment['status'],
                  'boiler_assignment_sha256':sha(ASSIGNMENT),
                  'example_day':example,'annual':annual}
    (output / 'gas-validation.json').write_text(json.dumps(validation,indent=2)+'\n')
    provenance = {
        'home_id':'SYN-H05', 'source_sha256':hashes,
        'confirmed_inputs_snapshot_sha256':sha(params_file), 'water_request_sha256':sha(request_file),
        'boiler_assignment_sha256':sha(ASSIGNMENT), 'boiler_assignment':assignment,
        'renderer_sha256':sha(Path(__file__)), 'numpy':np.__version__, 'pandas':pd.__version__,
        'scenario_assumptions':[
            f'Assigned synthetic boiler effective useful-heat/fuel-input ratio {boiler_efficiency:g} on an HHV basis. The donor boiler efficiency remains unknown.',
            assignment['rationale'],
            assignment['interpretation'],
            assignment['loss_boundary'],
            'Alternative efficiency scenarios hold the existing HVAC useful heat fixed; they are not confidence bounds.',
            'Cooking fuel reuses the existing native run gas_range_input_W (3kW while range_on); no new meal or power assumption.',
            'DHW uses confirmed well-mixed tank controls, start-of-minute public indoor temperatures, daily inlet and matched water requests. Standby heat is not fed back into the fixed HVAC history.',
            'Gas end-use values are GJ of fuel energy over each one-minute interval, not GJ/min measurements or a volumetric gas meter.',
            'Initial tank60C/off applies once2015-01-01; no resets at day/year boundaries. No standing-pilot fuel or pipe purge/distribution loss.'
        ], 'boiler_benchmark_url':assignment['source_url'],
        'confirmed_design':'Design/western-gas.md and gas-confirmed-inputs.json',
        'BTU_definition':'International Table BTU:1.05505585262kJ',
        'unit_checks':'bounded/equal/unreachable mixing, no draw, one-minute fuel conversion, tank initial state and heat conservation pass',
    }
    (output / 'gas-provenance.json').write_text(json.dumps(provenance,indent=2)+'\n')
    print(json.dumps(validation,indent=2),flush=True)
    return validation


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=OUT)
    parser.add_argument('--boiler-efficiency', type=float, default=None,
                        help='Optional assertion; must match boiler-assignment.json')
    parser.add_argument('--prepare-inputs-only', action='store_true')
    parser.add_argument('--skip-minute-csv', action='store_true')
    args = parser.parse_args()
    if args.prepare_inputs_only:
        source_inputs(args.output)
        print('Prepared and verified H05 gas source arrays',flush=True)
    else:
        generate(args.output,args.boiler_efficiency,write_csv=not args.skip_minute_csv)
