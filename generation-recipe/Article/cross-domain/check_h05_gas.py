"""Independently read back H05 gas exports and audit a boiler assignment change.

Run after h05_gas.py has finished:
    python Article/cross-domain/check_h05_gas.py

The assignment is read from boiler-assignment.json. The historical comparison
uses the frozen 0.80-efficiency results, never a second call to the generator.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = HERE / 'H05'
BASELINE = ROOT / 'Article/.build/h05-boiler-resolution-before/Article__cross-domain__H05__gas-results.npz'
N = 1096 * 1440
ORIGIN = pd.Timestamp('2015-01-01T08:00:00Z')
BASELINE_EFFICIENCY = 0.80
NATIVE = ROOT / '.private/native-household-run/H05/SYN-H05/minute.csv.gz'


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def expected_clock(start, count):
    utc = pd.date_range(ORIGIN + pd.Timedelta(minutes=start), periods=count, freq='min')
    return utc, utc.strftime('%Y-%m-%dT%H:%M:%SZ').to_numpy(), (utc.tz_localize(None) - pd.Timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S-08:00').to_numpy()


def close(actual, expected, *, atol=1e-10, rtol=2e-14):
    np.testing.assert_allclose(actual, expected, atol=atol, rtol=rtol, equal_nan=True)


def run(output=OUT, baseline=BASELINE):
    output, baseline = Path(output), Path(baseline)
    assignment_path = output / 'boiler-assignment.json'
    assignment = json.loads(assignment_path.read_text())
    eta = float(assignment['efficiency_HHV'])
    assert 0 < eta <= 1 and assignment['heating_value_basis'] == 'HHV'
    params = json.loads((output / 'gas-confirmed-inputs.json').read_text())
    capacity = float(params['Confirmed hot water tank capacity (L)'])
    recovery = float(params['Confirmed water heater recovery efficiency'])
    ua = float(params['Confirmed tank standby heat-loss coefficient (W/K)'])
    rated_btu_h = float(params['Confirmed water heater burner input (BTU/h)'])
    with np.load(output / 'gas-results.npz') as z:
        arrays = {name:z[name] for name in z.files}
    assert all(v.shape == (N,) for v in arrays.values())
    fuels = ['boiler_gas_GJ','dhw_gas_GJ','cooking_gas_GJ','total_gas_GJ']
    assert all(np.isfinite(arrays[k]).all() and (arrays[k] >= 0).all() for k in fuels)
    close(arrays['total_gas_GJ'], sum(arrays[k] for k in fuels[:3]), atol=1e-15)
    close(arrays['boiler_gas_GJ'] * eta * 1e6, arrays['boiler_useful_heat_kJ'], atol=1e-10)

    # Check the underlying native thermal/cooking inputs, not a generated
    # validation label or duplicated output helper.
    source_fields = ['timestamp_utc','datetime_local','gas_heat_delivered_W','gas_range_input_W']
    pos = 0
    native_errors = {'useful_heat_kJ':0., 'cooking_GJ':0.}
    for frame in pd.read_csv(NATIVE, usecols=source_fields, chunksize=64000):
        stop = pos + len(frame)
        assert stop <= N
        idx, _, local = expected_clock(pos, len(frame))
        assert pd.DatetimeIndex(pd.to_datetime(frame.timestamp_utc, utc=True)).equals(idx)
        assert np.array_equal(frame.datetime_local.to_numpy(), local)
        useful = frame.gas_heat_delivered_W.to_numpy() * .06
        cooking = frame.gas_range_input_W.to_numpy() * 60 / 1e9
        native_errors['useful_heat_kJ'] = max(native_errors['useful_heat_kJ'], float(np.max(np.abs(useful - arrays['boiler_useful_heat_kJ'][pos:stop]))))
        native_errors['cooking_GJ'] = max(native_errors['cooking_GJ'], float(np.max(np.abs(cooking - arrays['cooking_gas_GJ'][pos:stop]))))
        close(arrays['boiler_gas_GJ'][pos:stop], useful / (eta * 1e6), atol=1e-15)
        close(arrays['cooking_gas_GJ'][pos:stop], cooking, atol=1e-15)
        pos = stop
    assert pos == N
    range_on = np.zeros(N, dtype=bool)
    meals = json.loads((NATIVE.parent / 'meals.json').read_text())
    for event in meals:
        if event['range_on']:
            range_on[max(0,event['start']):min(N,event['end'])] = True
    assert np.array_equal(range_on, arrays['cooking_gas_GJ'] > 0)

    # First-law and hysteresis checks use stored temperatures and primary
    # quantities directly, independently of the model's saved residual field.
    start, end, draw = [arrays[k] for k in ['tank_start_C','tank_end_C','tank_draw_L']]
    assert start[0] == 60 and not arrays['tank_burner_on'][0]
    assert np.array_equal(start[1:],end[:-1])
    assert np.all(draw >= 0) and np.all(draw <= capacity)
    assert np.all(draw <= arrays['domestic_L'] + 1e-10)
    on = arrays['tank_burner_on']
    assert on[start <= 55].all() and not on[start >= 60].any()
    retain = (start[1:] > 55) & (start[1:] < 60)
    assert np.array_equal(on[1:][retain], on[:-1][retain])
    close(arrays['dhw_gas_GJ'], on * rated_btu_h * 1.05505585262 / (60 * 1e6), atol=1e-15)
    stored = capacity * 4.186 * (end - start)
    incoming = recovery * arrays['dhw_gas_GJ'] * 1e6
    standby = ua * (start - arrays['indoor_C']) * .06
    drawn = 4.186 * draw * (start - arrays['inlet_C'])
    balance = stored - incoming + standby + drawn
    maximum_heat_error = float(np.max(np.abs(balance)))
    assert maximum_heat_error < 1e-8
    assert not arrays['warm40_target_missed'].any()
    assert not arrays['washer30_target_missed'].any()
    assert not arrays['tank_draw_over_capacity'].any()

    # Read every exported field and both clocks, including blank delivery
    # temperatures in intervals without the associated draw.
    exported = pd.read_csv(output / 'gas-minute.csv', nrows=0).columns.tolist()
    assert exported[:2] == ['timestamp_utc','datetime_local']
    assert set(exported[2:]).issubset(arrays)
    max_errors = {k:0. for k in exported[2:] if arrays[k].dtype != bool}
    integral = 0.
    rounded_heat_error = 0.
    pos = 0
    for frame in pd.read_csv(output / 'gas-minute.csv', chunksize=64000):
        stop = pos + len(frame)
        assert stop <= N
        _, utc, local = expected_clock(pos,len(frame))
        assert np.array_equal(frame.timestamp_utc.to_numpy(),utc)
        assert np.array_equal(frame.datetime_local.to_numpy(),local)
        for key in exported[2:]:
            actual, expected = frame[key].to_numpy(), arrays[key][pos:stop]
            if expected.dtype == bool:
                assert np.array_equal(actual,expected)
            else:
                assert np.array_equal(np.isnan(actual),np.isnan(expected))
                finite = np.isfinite(expected)
                if finite.any():
                    error = float(np.max(np.abs(actual[finite]-expected[finite])))
                    max_errors[key] = max(max_errors[key],error)
                    assert error < 6e-13, (key,error,pos)
        integral += float(frame.total_gas_GJ.sum())
        rounded_balance = (capacity * 4.186 * (frame.tank_end_C-frame.tank_start_C)
                           - recovery * frame.dhw_gas_GJ * 1e6
                           + ua * (frame.tank_start_C-arrays['indoor_C'][pos:stop]) * .06
                           + 4.186 * frame.tank_draw_L * (frame.tank_start_C-arrays['inlet_C'][pos:stop]))
        rounded_heat_error = max(rounded_heat_error,float(np.max(np.abs(rounded_balance))))
        pos = stop
    assert pos == N and rounded_heat_error < 1e-6

    daily = pd.read_csv(output / 'gas-daily.csv')
    assert len(daily) == 1096
    _, utc, local = expected_clock(0,N)
    assert np.array_equal(daily.timestamp_utc.to_numpy(),utc[::1440])
    assert np.array_equal(daily.datetime_local.to_numpy(),local[::1440])
    assert np.array_equal(daily.date_local.to_numpy(), np.array([v[:10] for v in local[::1440]]))
    summed = fuels + ['boiler_useful_heat_kJ','tank_draw_L','tank_standby_kJ','tank_draw_heat_kJ','tank_storage_change_kJ']
    for key in summed:
        close(daily[key].to_numpy(), arrays[key].reshape(1096,1440).sum(axis=1), atol=1e-9)
    for flag in ['warm40_target_missed','washer30_target_missed']:
        assert np.array_equal(daily[flag+'_minutes'],arrays[flag].reshape(1096,1440).sum(axis=1))
    annual = pd.read_csv(output / 'gas-annual-summary.csv')
    assert annual.year.to_list() == [2015,2016,2017]
    years = np.array([int(v[:4]) for v in local[::1440]])
    for row in annual.to_dict('records'):
        year = int(row['year'])
        assert row['timestamp_utc'] == f'{year}-01-01T08:00:00Z'
        assert row['datetime_local'] == f'{year}-01-01 00:00:00-08:00'
        selected = years == year
        for key in fuels + ['tank_draw_L']:
            close(row[key], float(daily.loc[selected,key].sum()), atol=2e-9)
        useful = float(daily.loc[selected,'boiler_useful_heat_kJ'].sum())
        fixed = float(daily.loc[selected,['dhw_gas_GJ','cooking_gas_GJ']].sum().sum())
        for alternative in assignment['sensitivity_efficiencies_HHV']:
            close(row[f'total_gas_GJ_at_boiler_efficiency_{alternative:.2f}'], useful / (alternative * 1e6) + fixed, atol=2e-10)
    events = pd.read_csv(output / 'gas-events.csv')
    for kind, key in [('boiler','boiler_gas_GJ'),('dhw-burner','dhw_gas_GJ'),('cooking','cooking_gas_GJ')]:
        close(float(events.loc[events.end_use==kind,'fuel_GJ'].sum()),float(arrays[key].sum()),atol=1e-9)

    # Frozen baseline audit: only space-heating fuel and the resulting total
    # can change when the declared boiler conversion ratio changes.
    with np.load(baseline) as z:
        assert set(z.files) == set(arrays)
        unchanged = []
        for key in z.files:
            if key not in ['boiler_gas_GJ','total_gas_GJ']:
                assert np.array_equal(z[key],arrays[key],equal_nan=True), key
                unchanged.append(key)
        before_space = z['boiler_gas_GJ']
        before_total = z['total_gas_GJ']
        scaling = arrays['boiler_gas_GJ']-before_space*BASELINE_EFFICIENCY/eta
        assert np.max(np.abs(scaling)) < 1e-15
        close(arrays['total_gas_GJ'],before_total-before_space+arrays['boiler_gas_GJ'],atol=1e-15)
        before_integral = float(before_total.sum())
        before_space_integral = float(before_space.sum())

    input_hashes = {str(p.relative_to(ROOT)):sha(p) for p in [assignment_path,baseline,NATIVE,output/'gas-results.npz',output/'gas-minute.csv',output/'gas-daily.csv',output/'gas-annual-summary.csv',output/'gas-events.csv']}
    common = {'home_id':'SYN-H05','boiler_efficiency_HHV':eta,'boiler_assignment_status':assignment['status'],
              'boiler_assignment_sha256':sha(assignment_path),'source_and_output_sha256':input_hashes,
              'checker_sha256':sha(Path(__file__))}
    report = {**common,'minute_rows_read_back':N,'timestamps_and_local_clock_match':True,
              'source_numerical_max_absolute_error_by_field':max_errors,
              'native_source_max_absolute_errors':native_errors,
              'rounded_csv_GJ_integral_error':integral-float(arrays['total_gas_GJ'].sum()),
              'rounded_csv_max_tank_balance_residual_kJ':rounded_heat_error,
              'unrounded_max_independent_tank_balance_residual_kJ':maximum_heat_error,
              'cooking_minutes_match_every_archived_range_on_interval':True,
              'daily_and_annual_integrals_match_unrounded_arrays':True,
              'all_exported_fields_checked':exported[2:]}
    change = {**common,'baseline_efficiency_HHV':BASELINE_EFFICIENCY,
              'current_efficiency_HHV':eta,'pointwise_space_fuel_multiplier':BASELINE_EFFICIENCY/eta,
              'maximum_pointwise_scaling_residual_GJ':float(np.max(np.abs(scaling))),
              'unchanged_arrays':unchanged,
              'baseline_total_GJ':before_integral,'current_total_GJ':float(arrays['total_gas_GJ'].sum()),
              'baseline_space_heating_GJ':before_space_integral,'current_space_heating_GJ':float(arrays['boiler_gas_GJ'].sum()),
              'total_fuel_reduction_GJ':before_integral-float(arrays['total_gas_GJ'].sum()),
              'checks':{'every_native_useful_heat_and_cooking_minute':True,'all_CSV_fields_and_clocks':True,
                        'independent_tank_physics':True,'daily_and_annual_integrals':True,
                        'all_non_boiler_arrays_unchanged':True,'pointwise_baseline_scaling':True}}
    (output/'gas-csv-readback.json').write_text(json.dumps(report,indent=2)+'\n')
    (output/'boiler-change-validation.json').write_text(json.dumps(change,indent=2)+'\n')
    print(json.dumps({'rows':N,'efficiency_HHV':eta,'maximum_CSV_rounding_error':max(max_errors.values()),
                      'total_fuel_reduction_GJ':change['total_fuel_reduction_GJ'],'checks':change['checks']},indent=2))
    return report,change


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=OUT)
    parser.add_argument('--baseline',type=Path,default=BASELINE)
    args=parser.parse_args()
    run(args.output,args.baseline)
