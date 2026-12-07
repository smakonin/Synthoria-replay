"""Independent array/ledger/physics audit of the 56-home gas run.

This checker does not call the gas generator or its splitting/mixing helpers.
It reconstructs end-use boundaries from frozen assignments and native inputs.
"""
from pathlib import Path
import argparse
import hashlib
import json

import numpy as np
import pandas as pd

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
RUN=ROOT/'.private/township-utilities-run'
N=1096*1440
ORIGIN=np.datetime64('2015-01-01T08:00:00')
COEFFICIENTS={'Basic':1.8,'Standard':1.2,'Upgraded':.8}


def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def arrays(path):
    with np.load(path) as z:return {k:z[k] for k in z.files}


def equal(a,b,atol=1e-10):
    np.testing.assert_allclose(a,b,atol=atol,rtol=2e-13,equal_nan=True)


def audit_home(home_id,run=RUN):
    cache=run/'input-cache';folder=run/'homes'/home_id
    records=json.loads((cache/'records.json').read_text());h=records[home_id]['values']
    assignments=json.loads((HERE/'township-inputs/heating-efficiency-assignments.json').read_text())['homes'][home_id]
    a=arrays(folder/'gas-results.npz');s=arrays(cache/(home_id+'-gas-source.npz'));w=arrays(folder/'water-request-minute.npz')
    assert all(v.shape==(N,) for v in a.values())
    assert all(np.isfinite(a[k]).all() and (a[k]>=0).all() for k in ['boiler_gas_GJ','furnace_gas_GJ','fireplace_gas_GJ','space_heating_gas_GJ','dhw_gas_GJ','cooking_gas_GJ','total_gas_GJ'])
    equal(a['total_gas_GJ'],a['boiler_gas_GJ']+a['furnace_gas_GJ']+a['fireplace_gas_GJ']+a['dhw_gas_GJ']+a['cooking_gas_GJ'],1e-15)
    equal(a['space_heating_gas_GJ'],a['boiler_gas_GJ']+a['furnace_gas_GJ']+a['fireplace_gas_GJ'],1e-15)
    # Auxiliary operation identifies which known delivered-capacity source ran.
    capacity=(float(h['Floor area (m²)'])*COEFFICIENTS[h['Insulation / envelope']])*48
    furnace=(s['primary_gas_aux_W']==300)*capacity
    boiler=(s['primary_gas_aux_W']==50)*capacity+(s['supplemental_boiler_pump_W']==50)*capacity*.25
    fireplace=s['gas_heat_delivered_W']-boiler-furnace
    assert fireplace.min()>=-2e-6
    fireplace[np.abs(fireplace)<2e-6]=0
    totals={}
    for kind,power in [('boiler',boiler),('furnace',furnace),('fireplace',fireplace)]:
        eta=assignments['gas_efficiency_HHV'][kind]
        actual=a[kind+'_gas_GJ']
        if eta is None:
            assert not power.any() and not actual.any(),(home_id,kind)
        else:equal(actual,power*.06/1e6/eta,1e-15)
        equal(a[kind+'_useful_heat_kJ'],power*.06,2e-7)
        totals[kind]=float(actual.sum())
    equal(a['space_heating_useful_heat_kJ'],s['gas_heat_delivered_W']*.06,2e-7)
    equal(a['cooking_gas_GJ'],s['gas_range_input_W']*.06/1e6,1e-15)
    if h['Cooking fuel']=='Electricity':assert not a['cooking_gas_GJ'].any()
    else:assert h['Cooking fuel']=='Natural gas'
    cap=float(h['Confirmed hot water tank capacity (L)']);ua=float(h['Confirmed tank standby heat-loss coefficient (W/K)'])
    recovery=float(h['Confirmed water heater recovery efficiency']);rate=float(h['Confirmed water heater burner input (BTU/h)'])
    t,end,draw=a['tank_start_C'],a['tank_end_C'],a['tank_draw_L']
    assert t[0]==60 and np.array_equal(t[1:],end[:-1])
    on=a['tank_burner_on'];prior=np.r_[False,on[:-1]]
    assert on[t<=55].all() and not on[t>=60].any()
    middle=(t>55)&(t<60);assert np.array_equal(on[middle],prior[middle])
    equal(a['dhw_gas_GJ'],on*rate/60*1.05505585262/1e6,1e-15)
    expected_draw=w['direct_tank_L'].copy()
    delivery_errors={}
    for request,target,hot,delivered,flag in [('warm40_L',40,'mixed40_tank_L','delivered40_C','warm40_target_missed'),('washer30_L',30,'mixed30_tank_L','delivered30_C','washer30_target_missed')]:
        positive=w[request]>0
        fraction=np.divide(target-s['inlet_C'],t-s['inlet_C'],out=np.zeros(N),where=t!=s['inlet_C'])
        fraction=np.clip(fraction,0,1)
        expected=w[request]*fraction
        equal(a[hot],expected,2e-12);expected_draw+=expected
        actual_delivery=np.where(positive,fraction*t+(1-fraction)*s['inlet_C'],np.nan)
        equal(a[delivered],actual_delivery,2e-12)
        expected_flag=positive&((target<np.minimum(t,s['inlet_C']))|(target>np.maximum(t,s['inlet_C'])))
        assert np.array_equal(a[flag],expected_flag)
        delivery_errors[flag]=int(expected_flag.sum())
    equal(draw,expected_draw,3e-12)
    assert (draw<=cap).all() and (draw<=w['domestic_L']+1e-10).all()
    equal(a['tank_draw_heat_kJ'],4.186*draw*(t-s['inlet_C']),1e-10)
    balance=cap*4.186*(end-t)-recovery*a['dhw_gas_GJ']*1e6+ua*(t-s['indoor_C'])*.06+4.186*draw*(t-s['inlet_C'])
    residual=float(np.max(np.abs(balance)));assert residual<1e-8
    daily=pd.read_csv(folder/'gas-daily.csv');assert len(daily)==1096 and (daily.home_id==home_id).all()
    dates=pd.date_range('2015-01-01',periods=1096,freq='D',tz='Etc/GMT+8')
    assert np.array_equal(daily.timestamp_utc.to_numpy(),dates.tz_convert('UTC').strftime('%Y-%m-%dT%H:%M:%SZ').to_numpy())
    assert np.array_equal(daily.datetime_local.to_numpy(),dates.strftime('%Y-%m-%d %H:%M:%S-08:00').to_numpy())
    sumkeys=['total_gas_GJ','space_heating_gas_GJ','boiler_gas_GJ','furnace_gas_GJ','fireplace_gas_GJ','dhw_gas_GJ','cooking_gas_GJ','tank_draw_L']
    for key in sumkeys:equal(daily[key].to_numpy(),a[key].reshape(1096,1440).sum(axis=1),1e-9)
    annual=pd.read_csv(folder/'gas-annual-summary.csv');assert annual.year.to_list()==[2015,2016,2017]
    for row in annual.to_dict('records'):
        mask=daily.date_local.str.startswith(str(row['year']))
        for key in sumkeys:equal(row[key],daily.loc[mask,key].sum(),2e-9)
    events=pd.read_csv(folder/'gas-events.csv');assert (events.home_id==home_id).all() and events.event_id.is_unique
    for kind,key in [('boiler','boiler_gas_GJ'),('furnace','furnace_gas_GJ'),('fireplace','fireplace_gas_GJ'),('dhw-burner','dhw_gas_GJ'),('cooking','cooking_gas_GJ')]:
        selected=events.end_use==kind
        equal(events.loc[selected,'fuel_GJ'].sum(),a[key].sum(),1e-9)
    parity=None
    if home_id=='SYN-H05':
        baseline=arrays(HERE/'H05/gas-results.npz')
        parity=all(np.array_equal(a[k],baseline[k],equal_nan=True) for k in baseline)
        assert parity,'H05 reference changed'
    return {'home_id':home_id,'minutes':N,'gas_total_GJ':float(a['total_gas_GJ'].sum()),
            'space_heating_GJ':float(a['space_heating_gas_GJ'].sum()),'space_gas_by_equipment_GJ':totals,
            'max_independent_tank_residual_kJ':residual,**delivery_errors,'H05_reference_bit_parity':parity,
            'checks':{'equipment_split_from_native_auxiliaries':True,'fuel_conversion_by_installed_end_use':True,
                      'all_minute_heat_conservation':True,'burner_hysteresis_and_fuel':True,'bounded_fixture_mixing':True,
                      'unattainable_target_flags_retained':True,'daily_annual_event_integrals':True},
            'source_npz_sha256':sha(cache/(home_id+'-gas-source.npz')),
            'gas_results_sha256':sha(folder/'gas-results.npz'),'water_requests_sha256':sha(folder/'water-request-minute.npz')}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--homes',nargs='*');parser.add_argument('--run',type=Path,default=RUN)
    parser.add_argument('--output',type=Path,default=HERE/'township-inputs/gas-independent-validation.json');args=parser.parse_args()
    records=[]
    for home in args.homes or [f'SYN-H{i:02}' for i in range(1,57)]:
        report=audit_home(home,args.run);records.append(report);print(json.dumps({k:report[k] for k in ['home_id','gas_total_GJ','warm40_target_missed','washer30_target_missed']}),flush=True)
    output={'home_count':len(records),'minutes_per_home':N,'household_minutes':len(records)*N,'homes':records,
            'code_sha256':sha(Path(__file__)),'assignment_sha256':sha(HERE/'township-inputs/heating-efficiency-assignments.json')}
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(output,indent=2)+'\n')


if __name__=='__main__':main()
