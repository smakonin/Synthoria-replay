"""Check persisted winter meters and exercise summer cooling for each home."""
import argparse
from datetime import date, timedelta
from pathlib import Path
from production_io import input_csv
import numpy as np
import pandas as pd
from generate_household_loads import inputs,RELEASE,explicit_loads,banks,SEED
from production_meter import hvac
from production_weather import weather


def validate(directory):
    fixtures=pd.read_csv(RELEASE/'household-lighting-fixtures.csv')
    summer=[date(2015,7,1)+timedelta(days=i) for i in range(21)]
    bank=banks()['whole_cycle']
    met=weather(195,SEED)
    offset=181*1440
    length=14*1440
    summer_met=tuple(x[offset:offset+length] for x in met[:-1])+(met[-1],)
    reports=[]
    for home,rec in inputs().items():
        h=rec['values']
        f=pd.read_csv(input_csv(directory/home/'minute.csv'))
        assert np.isfinite(f.select_dtypes('number')).all().all()
        time=pd.to_datetime(f.timestamp_utc,utc=True)
        assert time.iloc[0]==pd.Timestamp('2015-01-01T08:00Z') and time.diff().dropna().eq(pd.Timedelta(minutes=1)).all()
        def equal(x,y,tolerance=1e-5):
            assert np.allclose(x,y,atol=tolerance,rtol=0),home
        equal(f.indoor_C.iloc[0],21)
        equal(f.end_indoor_C.to_numpy()[:-1],f.indoor_C.to_numpy()[1:])
        components=['fridge','freezer','washer','dryer','dishwasher','indoor_lighting','outdoor_lighting',
            'electronics','extra_workstation','electric_range','private_ev','other_plug','primary_heating',
            'primary_gas_aux','cooling','supplemental_boiler_pump','supplemental_radiant','supplemental_baseboard','electric_fireplace']
        equal(f[[s+'_W' for s in components]].sum(axis=1),f.gross_demand_W)
        net=f.gross_demand_W+f.battery_charge_W-f.battery_discharge_W-f.pv_generation_W
        equal(net,f.grid_import_W-f.grid_export_W)
        equal(net,f.net_meter_W)
        assert not (f.grid_import_W*f.grid_export_W).any()
        assert not (f.battery_charge_W*f.battery_discharge_W).any()
        cap=h['Battery usable (kWh)']
        equal(np.diff(f.battery_end_kWh,prepend=cap*.5),
              (.9*f.battery_charge_W-f.battery_discharge_W/.9)/60000,1.1e-6)
        assert f.battery_end_kWh.between(0,cap).all()
        assert f.battery_charge_W.max()<=cap*500 and f.battery_discharge_W.max()<=cap*500
        assert (f.battery_charge_W<=np.maximum(0,-(f.gross_demand_W-f.pv_generation_W))+1e-5).all()
        assert (f.battery_discharge_W<=np.maximum(0,f.gross_demand_W-f.pv_generation_W)+1e-5).all()
        assert bool(f.pv_generation_W.any())==(h['PV installed']=='Yes')
        assert f.pv_generation_W.max()<=1000*(h.get('PV inverter rating (kW AC)') or 0)+1e-6
        assert f.panel_snow_cover_fraction.between(0,1).all()
        equal(f.supplemental_radiant_W,f.supplemental_baseboard_W)
        if home in ('SYN-H11','SYN-H39'):assert f.supplemental_radiant_W.max()==1500
        if home in ('SYN-H04','SYN-H32'):assert f.supplemental_boiler_pump_W.max()==50
        if home in ('SYN-H28','SYN-H56'):assert f.electric_fireplace_W.max()==1500
        ctrl={}
        fx=fixtures[fixtures.home_id==home].to_dict('records')
        app,awake,times,*_=explicit_loads(rec,fx,summer,SEED,bank,ctrl)
        gains=app.indoor_lighting_W+app.fridge_W+app.electronics_W
        t=hvac(h,times,awake,ctrl,gains.to_numpy(),SEED,summer_met)
        if h['Cooling']=='Portable air conditioner':
            runs=t.cooling_W>0
            assert runs.any() and ctrl['Living room 1'][:length][runs].all()
            equal(t.cooling_W[runs],1000)
            equal(t.cooling_delivered_W[runs],2000)
        assert bool(t.cooling_W.any())==(h['Cooling']!='No air conditioning')
        reports.append(dict(home=home,minutes=len(f),gross_kWh=f.gross_demand_W.sum()/60000,
            import_kWh=f.grid_import_W.sum()/60000,export_kWh=f.grid_export_W.sum()/60000,
            pv_kWh=f.pv_generation_W.sum()/60000,battery_charge_kWh=f.battery_charge_W.sum()/60000,
            battery_discharge_kWh=f.battery_discharge_W.sum()/60000,
            max_meter_balance_error_W=(net-f.net_meter_W).abs().max(),
            summer_cooling_test_kWh=t.cooling_W.sum()/60000))
    assert len(reports)==56
    return pd.DataFrame(reports)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    parser.add_argument('report',type=Path)
    args=parser.parse_args()
    validate(args.directory).to_csv(args.report,index=False)
