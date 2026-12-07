"""Physics, boundary and continuation checks independent of a final pilot fit."""
from pathlib import Path
from datetime import timezone,timedelta
import hashlib
import json
import numpy as np
import pandas as pd
import household_thermal as model

ROOT=Path(__file__).resolve().parent
HOMES=json.loads((ROOT/'thermal-test-inputs.json').read_text())['homes']
LOCAL=timezone(timedelta(hours=-8))
results=[]


def state(home,when,indoor=21.,mode='heating',heating=False,cooling=False,mean=10.):
    local=pd.Timestamp(when).tz_convert(LOCAL);day=local.strftime('%Y-%m-%d')
    history=[dict(date=(local.normalize()-pd.Timedelta(days=k)).strftime('%Y-%m-%d'),mean_C=mean,minutes=1440) for k in range(7,0,-1)]
    return dict(schema_version=1,home_id=home['Synthoria home ID'],indoor_C=indoor,
        seasonal_mode=mode,heating_on=heating,cooling_on=cooling,window_open=False,
        night_window_eligible=False,next_timestamp_utc=str(pd.Timestamp(when)),local_day=None,
        day_temperature_sum_C=0.,day_temperature_minutes=0,completed_local_days=history,
        mode_checked_day=None,last_7day_outdoor_mean_C=mean)


def one(home,*,indoor=21.,temperature=0.,awake=1,asleep=0,mode='heating',heating=False,cooling=False,
        when='2015-06-15T20:00:00Z',mean=10.,wind=None,close=None):
    t=pd.date_range(when,periods=1,freq='min')
    f,s=model.simulate(home,t,np.array([temperature]),np.array([awake]),np.array([asleep]),np.zeros(1),
        state(home,when,indoor,mode,heating,cooling,mean),
        wind_m_s=None if wind is None else np.array([wind]),
        morning_window_close=None if close is None else np.array([close]))
    return f.iloc[0],s


def passed(name):results.append(name)


expected={'SYN-H03':(336.,16128.,8736.,0.),'SYN-H05':(244.,11712.,0.,0.),
    'SYN-H06':(120.,5760.,0.,0.),'SYN-H31':(280.,13440.,7280.,3360.),
    'SYN-H33':(360.,17280.,17280.,4320.),'SYN-H34':(114.,5472.,0.,0.)}
for name,values in expected.items():
    p=model.parameters(HOMES[name])
    assert np.allclose([p['UA_W_per_K'],p['heating_capacity_W'],p['heat_pump_capacity_W'],p['cooling_capacity_W']],values,atol=1e-10,rtol=0)
passed('Six actual home capacities independently match envelope×area×confirmed design differences')

home=HOMES['SYN-H06'];start=pd.Timestamp('2015-01-01T08:00:00Z')
times=pd.date_range(start,periods=100,freq='min')
f,end=model.simulate(home,times,np.full(100,10.),np.zeros(100),np.zeros(100),np.zeros(100),state(home,start,30.))
closed_form=10+20*(1-60*120/25000000)**100
assert abs(end['indoor_C']-closed_form)<1e-12
assert not f.heating_on.any()
passed('Passive cooling matches the independent discrete heat-equation solution with C=25MJ/K')

f,end=model.simulate(home,pd.date_range(start,periods=60,freq='min'),np.full(60,20.),np.zeros(60),np.ones(60),np.full(60,70.))
assert np.array_equal(f.indoor_C.to_numpy(),np.full(60,21.)) and end['indoor_C']==21.
assert not f.heating_on.any()
passed('120W of 50W sleeping-person plus70W appliance gains exactly offsets120W envelope loss')

for awake,asleep,setpoint in [(1,0,24.),(0,1,21.),(0,0,21.)]:
    for indoor,old,expected_on in [(setpoint-.5,False,True),(setpoint+.5,True,False),(setpoint,True,True),(setpoint,False,False)]:
        row,_=one(home,indoor=indoor,awake=awake,asleep=asleep,heating=old)
        assert row.heating_on==expected_on and row.heating_setpoint_C==setpoint
passed('Heating hysteresis inclusive edges and retained states at awake/sleep/away setpoints')

for outdoor,expected_cop in [(-40,1.4),(-24,1.4),(-15,1.8),(-2,2.5),(2,2.8),(8,3.4),(15,4.),(40,4.)]:
    row,_=one(HOMES['SYN-H33'],temperature=outdoor)
    assert abs(row.heating_electric_W-17280/expected_cop)<1e-8
    assert row.heating_delivered_W==17280 and row.gas_delivered_W==0
passed('Heat-pump electric input matches assigned full thermal capacity/COP at all points and endpoint holds')

for name in ['SYN-H03','SYN-H31']:
    row,_=one(HOMES[name],temperature=-2.)
    assert row.gas_aux_W==50 and row.gas_delivered_W==expected[name][1] and row.heating_electric_W==0
    row,_=one(HOMES[name],temperature=-1.999)
    assert row.gas_delivered_W==0 and row.gas_aux_W==0 and row.heating_delivered_W==expected[name][2]
passed('Both actual dual-fuel roles use gas at -2C and heat pump immediately above, without double delivery')

for outdoor,cop in [(0,4.5),(18,4.5),(25,4.),(33,3.5),(35,3.4),(40,3.),(50,3.)]:
    row,_=one(HOMES['SYN-H33'],indoor=25.,temperature=outdoor,mode='cooling',mean=20.)
    assert row.cooling_delivered_W==4320 and abs(row.cooling_electric_W-4320/cop)<1e-8
    assert row.heating_delivered_W==0
passed('Cooling full-capacity/COP points and endpoint holds; no simultaneous heating')

for indoor,old,expected_on in [(21.5,False,True),(20.5,True,False),(21.,True,True),(21.,False,False)]:
    row,_=one(HOMES['SYN-H33'],indoor=indoor,temperature=25.,mode='cooling',cooling=old,mean=20.)
    assert row.cooling_on==expected_on and row.cooling_setpoint_C==21.
row,_=one(HOMES['SYN-H33'],indoor=24.5,temperature=30.,awake=0,asleep=0,mode='cooling',mean=20.)
assert row.cooling_on and row.cooling_setpoint_C==24.
row,_=one(HOMES['SYN-H33'],indoor=30.,temperature=30.,awake=0,asleep=1,mode='cooling',cooling=True,mean=20.)
assert not row.cooling_on and np.isnan(row.cooling_setpoint_C)
passed('Cooling inclusive band, awake21C/away24C, and no invented sleeping cooling target')

for old,mean,expected_mode in [('heating',18.,'cooling'),('heating',17.999,'heating'),('cooling',14.,'heating'),('cooling',14.001,'cooling')]:
    row,_=one(home,mode=old,mean=mean,when='2015-06-15T08:00:00Z')
    assert row.seasonal_mode==expected_mode
passed('Seven-complete-day mean selects seasonal mode at inclusive18/14C thresholds')

times=pd.date_range(start,periods=8*1440+1,freq='min')
outside=np.full(len(times),20.);awake=np.ones(len(times));asleep=np.zeros(len(times));gains=np.full(len(times),100.)
whole,whole_state=model.simulate(home,times,outside,awake,asleep,gains)
assert (whole.iloc[:7*1440].seasonal_mode=='heating').all()
assert whole.iloc[7*1440].seasonal_mode=='cooling'
passed('Startup stays in heatingJan1–7 and first seasonal check usesJan1–7 atJan8 midnight')

first=4937
a,sa=model.simulate(home,times[:first],outside[:first],awake[:first],asleep[:first],gains[:first])
b,sb=model.simulate(home,times[first:],outside[first:],awake[first:],asleep[first:],gains[first:],json.loads(json.dumps(sa)))
combined=pd.concat([a,b])
assert combined.equals(whole) and sb==whole_state
passed('Arbitrary mid-day JSON state transfer reproduces every output and final state exactly across theJan8 check')

for wind,ach in [(3.999,1.5),(4.,2.5)]:
    row,_=one(HOMES['SYN-H33'],indoor=23.,temperature=22.,mode='cooling',mean=20.,when='2015-06-16T04:00:00Z',wind=wind,close=False)
    assert row.window_open and not row.cooling_on
    expected_flow=1200*(300*2.4)*ach/3600*(-1)
    assert abs(row.window_ventilation_W-expected_flow)<1e-10
row,_=one(HOMES['SYN-H33'],indoor=23.,temperature=22.00001,mode='cooling',mean=20.,when='2015-06-16T04:00:00Z',wind=4.,close=False)
assert not row.window_open and row.cooling_on
passed('20:00 window opening includes exactly1C gap; wind boost includes exactly4m/s and uses air-volume units')

row,s=one(HOMES['SYN-H33'],indoor=23.,temperature=22.,mode='cooling',mean=20.,when='2015-06-16T04:00:00Z')
assert row.window_open and row.window_ventilation_missing_inputs and row.window_ventilation_W==0
t=pd.date_range(pd.Timestamp(s['next_timestamp_utc']),periods=1,freq='min')
f,_=model.simulate(HOMES['SYN-H33'],t,np.array([22.]),np.array([1]),np.array([0]),np.zeros(1),s,wind_m_s=np.array([4.]),morning_window_close=np.array([True]))
assert not f.iloc[0].window_open and f.iloc[0].window_ventilation_W==0
passed('Missing wind/wake records do not invent extra ventilation; explicit adult-wake event closes windows')

capacity=250000*100
residual=(whole.end_indoor_C-whole.indoor_C)*capacity/60-(whole.envelope_W+whole.occupant_gain_W+whole.appliance_gain_W+whole.window_ventilation_W+whole.heating_delivered_W-whole.cooling_delivered_W)
assert abs(residual).max()<1e-6
assert np.array_equal(whole.indoor_C.to_numpy()[1:],whole.end_indoor_C.to_numpy()[:-1])
passed('Every minute conserves sensible energy and records start temperature before end-state transfer')

report=dict(status='pass',checks=results,checks_count=len(results),
    maximum_energy_balance_residual_W=float(abs(residual).max()),
    model_sha256=hashlib.sha256((ROOT/'household_thermal.py').read_bytes()).hexdigest(),
    verifier_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    source=json.loads((ROOT/'thermal-source-rules.json').read_text()),
    limits=['These verify equations and confirmed controls, not measured physical-home calibration.',
           'Supplemental, fireplace and portable-AC systems outside selectedsix require their own implementation.'])
(ROOT/'thermal-verification.json').write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n')
print(json.dumps({k:v for k,v in report.items() if k!='source'},indent=2))
