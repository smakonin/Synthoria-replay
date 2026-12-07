"""Independent readback of every roof's minute snow update and DC-to-AC conversion."""
from pathlib import Path
from production_io import input_csv
import argparse
import numpy as np
import pandas as pd
from generate_household_loads import inputs,RELEASE,SEED
from composite_inputs import solar
from production_weather import weather,START
from production_sky import cloud_field


def check(source,output):
    days=1096
    n=days*1440
    times=pd.date_range(START,periods=n,freq='min')
    east,north,up=solar(times)
    temp,_,_,_,snow,_=weather(days,SEED)
    sky=cloud_field(SEED,days)
    initial=pd.read_csv(RELEASE/'pv-initial-snow-cover-2015.csv').set_index('home_id')
    reports=[]
    for hid,rec in inputs().items():
        h=rec['values']
        if h['PV installed']!='Yes':continue
        f=pd.read_csv(input_csv(source/hid[4:]/hid/'minute.csv'),usecols=['pv_generation_W','panel_snow_cover_fraction','snow_timing_unknown'])
        theta,az=np.deg2rad([h['PV tilt (°)'],h['PV azimuth (°)']])
        beam=up*np.cos(theta)+(north*np.cos(az)+east*np.sin(az))*np.sin(theta)
        poa=1000*np.maximum(beam,0)*sky*(up>0)
        previous=np.r_[initial.loc[hid,'initial_panel_snow_cover_pct']/100,f.panel_snow_cover_fraction.to_numpy()[:-1]]
        before=np.minimum(1,previous+np.nan_to_num(snow))
        slide=(temp> -poa/80)*(.197/60)*np.sin(theta)
        expected=np.maximum(0,before-slide)
        np.testing.assert_allclose(f.panel_snow_cover_fraction,expected,atol=1.01e-6,rtol=0)
        np.testing.assert_array_equal(f.snow_timing_unknown,np.isnan(snow))
        raw=h['PV size (kW DC)']*poa*(1-.004*(temp+.03125*poa-25))
        dc=raw*(1-f.panel_snow_cover_fraction)*(.99*.985*.98*.98*.98*.995)
        rating=h['PV inverter rating (kW AC)']*1000
        z=dc/(rating/.96)
        ac=np.clip(dc*(.96/.9637)*(.9858-.0162*z)-(.0059/.9637)*rating,0,rating)
        err=(ac-f.pv_generation_W).abs().max()
        assert err<.01
        reports.append(dict(home=hid,minutes=n,tilt_deg=h['PV tilt (°)'],
            initial_snow_cover_pct=initial.loc[hid,'initial_panel_snow_cover_pct'],
            substitute_temperature=initial.loc[hid,'uses_substitute_temperature'],
            substitute_snowfall=initial.loc[hid,'uses_substitute_snowfall'],
            fresh_snow_minutes=int((snow>0).sum()),unknown_snow_minutes=int(np.isnan(snow).sum()),
            max_AC_readback_difference_W=err,generation_kWh=f.pv_generation_W.sum()/60000))
    assert len(reports)==11
    pd.DataFrame(reports).to_csv(output,index=False)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source',type=Path)
    p.add_argument('output',type=Path)
    a=p.parse_args()
    check(a.source,a.output)
