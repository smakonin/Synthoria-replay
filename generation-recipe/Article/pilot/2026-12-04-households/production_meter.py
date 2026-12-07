"""Whole-home thermal, photovoltaic, storage and utility meter simulation."""
import numpy as np
import pandas as pd
from composite_inputs import solar
from household_thermal import COEFFICIENTS, DUAL_CHANGEOVER, HEAT_COP_T, HEAT_COP, COOL_COP_T, COOL_COP
from production_weather import weather, HERE


def hvac(h,times,awake,controls,gains,seed,met):
    outside,wind,wet,dry,_,_=met
    n=len(times)
    home=h['Synthoria home ID']
    area=h['Floor area (m²)']
    ua=area*COEFFICIENTS[h['Insulation / envelope']]
    cap=48*ua
    primary,backup,cooling=(h[k] for k in ('Primary heating','Backup heating','Cooling'))
    portable=cooling=='Portable air conditioner'
    dual=home in DUAL_CHANGEOVER
    change=DUAL_CHANGEOVER.get(home,0)
    hp_capacity=ua*(24-change) if dual else cap
    furnace='Natural gas furnace'
    boiler='Natural gas boiler'
    heatcop=np.interp(outside,HEAT_COP_T,HEAT_COP)
    coolcop=np.interp(outside,COOL_COP_T,COOL_COP)
    temp=21.
    heating=True
    heat_on=cool_on=supp_on=night=window=False
    names=['indoor_C','primary_heating_W','primary_gas_aux_W','cooling_W','supplemental_boiler_pump_W',
        'supplemental_radiant_W','supplemental_baseboard_W','electric_fireplace_W','gas_heat_delivered_W',
        'cooling_delivered_W','end_indoor_C','window_heat_W']
    out=np.zeros((n,len(names)))
    delta=60/(250000*area)
    present=controls['present']
    people=50*present[:n]+25*awake
    living,family,bedroom=(controls[k] for k in ('Living room 1','Family room 1','Bedroom 1'))
    single=backup=='Gas fireplace'
    multiple='2 gas fireplaces' in backup
    rng=np.random.default_rng([seed,int(home[-2:]),384])
    day_air_end=-1
    for i in range(n):
        minute=i%1440
        if minute==0:
            if i>=7*1440:
                mean=outside[i-7*1440:i].mean()
                heating=True if mean<=14 else False if mean>=18 else heating
            span=slice(i+600,i+961)
            eligible=np.flatnonzero((present[span]>0)&(outside[span]>=12)&dry[span])
            air_start=i+600+int(rng.choice(eligible)) if rng.random()<.1 and len(eligible) else -1
            leave_heat=rng.random()<.1
        if minute==1200:
            night=times[i].month in (6,7,8) and outside[i-1200:i].max()>24
        if controls['wake'][i]:
            night=window=False
        if wet[i] or not present[i]:
            window=False
            day_air_end=-1
        if i==air_start:
            day_air_end=i+10
        airing=i<day_air_end
        if night and not heating and dry[i] and present[i] and 21<=outside[i]<=temp-1:
            window=True
        if not night or heating:window=False
        setpoint=24 if awake[i] else 21
        if not heating or (airing and not leave_heat):heat_on=False
        elif temp<=setpoint-.5:heat_on=True
        elif temp>=setpoint+.5:heat_on=False
        electric=aux=gas=delivered=0.
        if heat_on:
            gas_type=(primary if primary in (furnace,boiler) else backup) if dual and outside[i]<=change else primary
            if dual and outside[i]>change:gas_type='Heat pump'
            if gas_type in (furnace,boiler):
                gas=delivered=cap
                aux=300 if gas_type==furnace else 50
            elif gas_type in ('Heat pump','Geothermal','Electric baseboard'):
                delivered=hp_capacity if gas_type=='Heat pump' else cap
                cop=heatcop[i] if gas_type=='Heat pump' else 3.5 if gas_type=='Geothermal' else 1
                electric=delivered/cop
            else:raise ValueError((home,gas_type))
        if not heat_on or temp>=setpoint:supp_on=False
        elif temp<=setpoint-1:supp_on=True
        pump=radiant=baseboard=0.
        if supp_on and not dual:
            if backup==boiler:
                gas+=.25*cap
                delivered+=.25*cap
                pump=50
            if backup=='Electric radiant + electric baseboard':
                radiant=baseboard=1500
        fire=1500 if heating and multiple and bedroom[i] else 0
        gasfire=15000*.29307107*(int((single or multiple) and living[i])+int(multiple and family[i])) if heating else 0
        allowed=(not heating and cooling!='No air conditioning' and not window and not airing and
                 minute<1200 and (awake[i] or not present[i]) and (not portable or living[i]))
        coolset=21 if awake[i] else 24
        if not allowed:cool_on=False
        elif temp>=coolset+.5:cool_on=True
        elif temp<=coolset-.5:cool_on=False
        removed=(2000 if portable else ua*12) if cool_on else 0
        cool=removed/(2 if portable else coolcop[i])
        ach=2.5 if window and wind[i]>=4 else 1.5
        vent=.8*area*ach*(outside[i]-temp) if window or airing else 0
        end=temp+delta*(ua*(outside[i]-temp)+vent+people[i]+gains[i]+delivered+radiant+baseboard+fire+gasfire-removed)
        out[i]=temp,electric,aux,cool,pump,radiant,baseboard,fire,gas+gasfire,removed,end,vent
        temp=end
    return pd.DataFrame(out,columns=names)


def photovoltaic(h,times,controls,met):
    temp,_,_,_,snow,_=met
    n=len(times)
    if h['PV installed']!='Yes':return np.zeros(n),np.zeros(n)
    tilt,az=np.deg2rad([h['PV tilt (°)'],h['PV azimuth (°)']])
    east,north,up=solar(times)
    beam=(east*np.sin(az)+north*np.cos(az))*np.sin(tilt)+up*np.cos(tilt)
    poa=1000*np.where(up>0,np.maximum(beam,0),0)*controls['sky'][:n]
    initial=pd.read_csv(HERE.parents[2]/'final_dataset/pv-initial-snow-cover-2015.csv').set_index('home_id')
    cover=initial.loc[h['Synthoria home ID'],'initial_panel_snow_cover_pct']/100
    slide=.197*np.sin(tilt)/60
    covers=np.zeros(n)
    fresh=np.nan_to_num(snow)
    eligible=temp> -poa/80
    for i in range(n):
        cover=max(0,min(1,cover+fresh[i])-(slide if eligible[i] else 0))
        covers[i]=cover
    cell=temp+.03125*poa
    dc=h['PV size (kW DC)']*poa*(1-.004*(cell-25))*(1-covers)
    dc*=1-h['PV initial light-induced degradation (%)']/100
    for key in ('nameplate-rating','year-round soiling','module mismatch','wiring','connection'):
        dc*=1-h[f'PV {key} loss (%)']/100
    limit=1000*h['PV inverter rating (kW AC)']
    rated=h['PV inverter efficiency at rated power (%)']/100
    ratio=dc/(limit/rated)
    efficiency=rated/.9637*(-.0162*ratio-.0059/np.maximum(ratio,1e-12)+.9858)
    return np.clip(dc*efficiency,0,limit),covers


HVAC_CHANNELS=['primary_heating_W','primary_gas_aux_W','cooling_W','supplemental_boiler_pump_W',
               'supplemental_radiant_W','supplemental_baseboard_W','electric_fireplace_W']


def whole_home(h,times,awake,controls,frame,seed):
    met=weather(len(times)//1440,seed)
    f=hvac(h,times,awake,controls,frame.indoor_sensible_gain_W.to_numpy(),seed,met)
    pv,cover=photovoltaic(h,times,controls,met)
    gross=frame.appliance_plug_ev_subtotal_W.to_numpy()+f[HVAC_CHANNELS].sum(axis=1).to_numpy()
    cap=h['Battery usable (kWh)']
    charge=np.zeros(len(f));discharge=charge.copy();soc=charge.copy()
    if cap:
        state=.5*cap
        for i,net in enumerate(gross-pv):
            if net<0:charge[i]=min(-net,500*cap,(cap-state)*60000/.9)
            else:discharge[i]=min(net,500*cap,state*60000*.9)
            state=np.clip(state+(charge[i]*.9-discharge[i]/.9)/60000,0,cap)
            soc[i]=state
    net=gross+charge-discharge-pv
    return f.assign(occupants=controls['present'][:len(f)],gross_demand_W=gross,pv_generation_W=pv,
        panel_snow_cover_fraction=cover,snow_timing_unknown=np.isnan(met[4]),
        battery_charge_W=charge,battery_discharge_W=discharge,battery_end_kWh=soc,
        grid_import_W=np.maximum(net,0),grid_export_W=np.maximum(-net,0),net_meter_W=net)
