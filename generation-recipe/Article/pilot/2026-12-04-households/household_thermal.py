"""Minute household heat balance using the pinned workbook's confirmed rules.

Inputs use actual Home Inputs column headers. ``simulate`` returns (frame,state).
``indoor_C`` is the START temperature; ``heating_delivered_W`` is TOTAL heating
and already includes ``gas_delivered_W``. Gas fuel input is not inferred.

Window airflow is evaluated only when both wind and exact morning-close events
are supplied. Otherwise window status is recorded, additional window heat flow
is zero, and missing-input flags make the limitation explicit. No wake events,
wind values, gas efficiencies or extra ventilation factors are invented here.
"""
from datetime import timezone, timedelta
from pathlib import Path
import json
import numpy as np
import pandas as pd

LOCAL=timezone(timedelta(hours=-8))
START=pd.Timestamp('2015-01-01T08:00:00Z')
COEFFICIENTS={'Basic':1.8,'Standard':1.2,'Upgraded':.8}
HEAT_COP_T=np.array([-24.,-15.,-2.,2.,8.,15.])
HEAT_COP=np.array([1.4,1.8,2.5,2.8,3.4,4.])
COOL_COP_T=np.array([18.,25.,33.,35.,40.])
COOL_COP=np.array([4.5,4.,3.5,3.4,3.])
DUAL_CHANGEOVER={'SYN-H01':2.,'SYN-H29':2.,'SYN-H03':-2.,'SYN-H31':-2.}
SUPPORTED_PRIMARY={'Natural gas boiler','Natural gas furnace','Heat pump','Electric baseboard'}
_SOURCE=Path(__file__).with_name('thermal-source-rules.json')


def parameters(home_record):
    """Derive only confirmed capacities; reject systems needing additional rules."""
    home=str(home_record['Synthoria home ID'])
    area=float(home_record['Floor area (m²)'])
    envelope=str(home_record['Insulation / envelope'])
    if not np.isfinite(area) or area<=0 or envelope not in COEFFICIENTS:
        raise ValueError('Need a positive conditioned floor area and a confirmed envelope class.')
    primary=str(home_record['Primary heating']);backup=str(home_record['Backup heating'])
    cooling=str(home_record['Cooling'])
    if primary not in SUPPORTED_PRIMARY:
        raise ValueError(f'{home}: no implemented confirmed primary-heating rule for {primary!r}')
    gas_types={'Natural gas boiler','Natural gas furnace'}
    dual=('Heat pump' in [primary,backup] and bool(gas_types.intersection([primary,backup])))
    if dual and home not in DUAL_CHANGEOVER:
        raise ValueError(f'{home}: dual-fuel changeover is not confirmed.')
    if backup!='None' and not dual:
        raise ValueError(f'{home}: supplemental equipment requires its own confirmed capacity/control implementation.')
    if cooling not in {'No air conditioning','Heat pump cooling'}:
        raise ValueError(f'{home}: cooling equipment needs its explicit confirmed implementation.')
    ua=COEFFICIENTS[envelope]*area
    heat_capacity=ua*48. #24C indoors minus -24C outdoor design
    heat_pump=ua*(24-DUAL_CHANGEOVER[home]) if dual else (heat_capacity if primary=='Heat pump' else 0.)
    gas_type=next((x for x in [primary,backup] if x in gas_types),None)
    if cooling=='Heat pump cooling' and not (primary=='Heat pump' or backup=='Heat pump'):
        raise ValueError(f'{home}: cooling-capable heat pump is not in the heating equipment.')
    return dict(home_id=home,area_m2=area,envelope=envelope,UA_W_per_K=ua,
        thermal_capacity_J_per_K=250000*area,primary=primary,backup=backup,dual_fuel=dual,
        changeover_C=DUAL_CHANGEOVER.get(home),heating_capacity_W=heat_capacity,
        heat_pump_capacity_W=heat_pump,gas_type=gas_type,
        gas_auxiliary_W=50. if gas_type=='Natural gas boiler' else 300. if gas_type=='Natural gas furnace' else 0.,
        cooling_capacity_W=ua*12 if cooling=='Heat pump cooling' else 0.,
        conditioned_volume_m3=area*2.4)


def _numeric(name,values,n,*,counts=False,allow_missing=False):
    x=np.asarray(values,dtype=float)
    if x.shape!=(n,):raise ValueError(f'{name} must have exactly one value per minute.')
    valid=np.isfinite(x)
    if not allow_missing and not valid.all():raise ValueError(f'{name} must be finite.')
    if allow_missing and np.isinf(x).any():raise ValueError(f'{name} may contain missing values but not infinity.')
    if name!='temperature_C' and (x[valid]<0).any():raise ValueError(f'{name} must be nonnegative.')
    if counts and not np.equal(x,np.floor(x)).all():raise ValueError(f'{name} must contain integer counts.')
    return x


def _state(home,times,initial):
    if initial is None:
        if times[0]!=START:
            raise ValueError('A fresh simulation starts at2015-01-01T08:00Z (21C,heating). Later starts require a transferred initial_state.')
        return dict(schema_version=1,home_id=home,indoor_C=21.,seasonal_mode='heating',
            heating_on=False,cooling_on=False,window_open=False,night_window_eligible=False,
            next_timestamp_utc=str(START),local_day=None,day_temperature_sum_C=0.,
            day_temperature_minutes=0,completed_local_days=[],mode_checked_day=None)
    s=json.loads(json.dumps(initial))
    if s.get('home_id',home)!=home:raise ValueError('Thermal state belongs to another home.')
    if pd.Timestamp(s['next_timestamp_utc'])!=times[0]:raise ValueError('Thermal state must continue at its next UTC minute.')
    if s['seasonal_mode'] not in ['heating','cooling'] or not np.isfinite(s['indoor_C']):
        raise ValueError('Invalid seasonal mode or indoor state.')
    s['home_id']=home;s.setdefault('night_window_eligible',False)
    s.setdefault('window_open',False);s.setdefault('heating_on',False);s.setdefault('cooling_on',False)
    s.setdefault('local_day',None);s.setdefault('day_temperature_sum_C',0.)
    s.setdefault('day_temperature_minutes',0);s.setdefault('completed_local_days',[])
    s.setdefault('mode_checked_day',None)
    return s


def simulate(home_record,timesUTC,temperature_C,awake_count,asleep_count,sensible_gains_W,
             initial_state=None,*,wind_m_s=None,morning_window_close=None):
    """Simulate a contiguous minute interval and return ``(DataFrame,end_state)``.

    ``morning_window_close`` must identify the actual first at-home adult wake
    minute from the same resident sleep schedules used for counts. It cannot be
    inferred reliably from aggregate awake/asleep counts. Supply a boolean array.
    All supplied sensible appliance/lighting gains must already follow their
    workbook fractions; this function adds occupant heat75W awake/50W asleep.
    A missing wind/closure input leaves window heat exchange in record-only mode.
    """
    times=pd.DatetimeIndex(timesUTC)
    if times.tz is None or not len(times):raise ValueError('Need nonempty timezone-aware UTC minute timestamps.')
    times=times.tz_convert('UTC').as_unit('ns')
    if times[0].second or times[0].microsecond or times[0].nanosecond or not np.all(np.diff(times.asi8)==60000000000):
        raise ValueError('Timestamps must be consecutive minute interval starts.')
    n=len(times);p=parameters(home_record);s=_state(p['home_id'],times,initial_state)
    outside=_numeric('temperature_C',temperature_C,n)
    awake=_numeric('awake_count',awake_count,n,counts=True)
    asleep=_numeric('asleep_count',asleep_count,n,counts=True)
    gains=_numeric('sensible_gains_W',sensible_gains_W,n)
    if 'Adults' in home_record and 'Children' in home_record:
        if (awake+asleep>float(home_record['Adults'])+float(home_record['Children'])).any():
            raise ValueError('Occupant counts exceed this home roster.')
    wind=None if wind_m_s is None else _numeric('wind_m_s',wind_m_s,n,allow_missing=True)
    if morning_window_close is None:close=None
    else:
        close=np.asarray(morning_window_close)
        if close.shape!=(n,) or not np.isin(close,[False,True]).all():raise ValueError('morning_window_close must be a boolean minute mask.')
        close=close.astype(bool)
    local=times.tz_convert(LOCAL);days=local.strftime('%Y-%m-%d').to_numpy()
    local_minute=np.asarray(local.hour)*60+np.asarray(local.minute)
    cop_heat=np.interp(outside,HEAT_COP_T,HEAT_COP)
    cop_cool=np.interp(outside,COOL_COP_T,COOL_COP)
    columns=['indoor_C','end_indoor_C','heating_electric_W','gas_aux_W','cooling_electric_W',
        'heating_delivered_W','electric_heating_delivered_W','gas_delivered_W','cooling_delivered_W',
        'envelope_W','occupant_gain_W','appliance_gain_W','window_ventilation_W','heating_setpoint_C',
        'cooling_setpoint_C','heating_COP','cooling_COP','previous_7day_outdoor_mean_C']
    output=np.zeros((n,len(columns)));output[:,14]=np.nan;output[:,17]=np.nan
    mode_values=[];occupancy_values=[];windows=np.zeros(n,dtype=bool)
    ventilation_missing=np.zeros(n,dtype=bool);history_missing=np.zeros(n,dtype=bool)
    heating_flags=np.zeros(n,dtype=bool);cooling_flags=np.zeros(n,dtype=bool)
    last_mean=s.get('last_7day_outdoor_mean_C');mode_checks=0;incomplete_mode_checks=0
    for i in range(n):
        day=days[i]
        if s['local_day']!=day:
            if s['local_day'] is not None:
                if s['day_temperature_minutes']==1440:
                    s['completed_local_days'].append(dict(date=s['local_day'],mean_C=s['day_temperature_sum_C']/1440,minutes=1440))
                    s['completed_local_days']=s['completed_local_days'][-7:]
                elif s['day_temperature_minutes']:
                    raise ValueError('Cannot silently use a partial local day for a seasonal-mode mean.')
            s['local_day']=day;s['day_temperature_sum_C']=0.;s['day_temperature_minutes']=0
        if local_minute[i]==0 and s['mode_checked_day']!=day:
            if '2015-01-01'<=day<='2015-01-07':
                s['seasonal_mode']='heating';last_mean=None
            else:
                previous=s['completed_local_days'][-7:]
                expected=[(pd.Timestamp(day)-pd.Timedelta(days=j)).strftime('%Y-%m-%d') for j in range(7,0,-1)]
                if len(previous)==7 and [x['date'] for x in previous]==expected and all(x.get('minutes')==1440 for x in previous):
                    last_mean=float(np.mean([x['mean_C'] for x in previous]))
                    old=s['seasonal_mode']
                    if old=='heating' and last_mean>=18:s['seasonal_mode']='cooling'
                    elif old=='cooling' and last_mean<=14:s['seasonal_mode']='heating'
                    if old!=s['seasonal_mode']:s['heating_on']=False;s['cooling_on']=False
                    mode_checks+=1
                else:
                    last_mean=None;incomplete_mode_checks+=1
            s['mode_checked_day']=day
        if local_minute[i]==1200:s['night_window_eligible']=True
        if close is not None and close[i]:s['window_open']=False;s['night_window_eligible']=False
        indoor=float(s['indoor_C']);home=awake[i]+asleep[i]>0
        occupancy='awake' if awake[i]>0 else 'asleep' if home else 'away'
        heat_setpoint=24. if awake[i]>0 else 21.
        heat_electric=0.;gas_aux=0.;electric_heat=0.;gas_heat=0.;cooling=0.;cooling_electric=0.
        cool_setpoint=np.nan
        if s['seasonal_mode']=='heating':
            s['cooling_on']=False;s['window_open']=False
            if indoor<=heat_setpoint-.5:s['heating_on']=True
            elif indoor>=heat_setpoint+.5:s['heating_on']=False
            if s['heating_on']:
                # Source HUE1 explicitly uses gas at/below its threshold; apply
                # the same inclusive changeover convention to confirmed dual systems.
                use_gas=p['gas_type'] is not None and (not p['dual_fuel'] or outside[i]<=p['changeover_C'])
                if use_gas:gas_heat=p['heating_capacity_W'];gas_aux=p['gas_auxiliary_W']
                elif p['heat_pump_capacity_W']:
                    electric_heat=p['heat_pump_capacity_W'];heat_electric=electric_heat/cop_heat[i]
                else:electric_heat=p['heating_capacity_W'];heat_electric=electric_heat
        else:
            s['heating_on']=False
            if s['night_window_eligible'] and home and outside[i]<=indoor-1:
                s['window_open']=True
            enabled=p['cooling_capacity_W']>0 and occupancy!='asleep' and not s['window_open']
            if enabled:
                cool_setpoint=21. if occupancy=='awake' else 24.
                if indoor>=cool_setpoint+.5:s['cooling_on']=True
                elif indoor<=cool_setpoint-.5:s['cooling_on']=False
                if s['cooling_on']:cooling=p['cooling_capacity_W'];cooling_electric=cooling/cop_cool[i]
            else:s['cooling_on']=False
        ventilation=0.
        if s['window_open']:
            if wind is not None and np.isfinite(wind[i]) and close is not None:
                ach=2.5 if wind[i]>=4 else 1.5
                #1.2kJ/(m³K) × volume × ACH /3600s converts to W/K.
                ventilation=1200*p['conditioned_volume_m3']*ach/3600*(outside[i]-indoor)
            else:ventilation_missing[i]=True
        envelope=p['UA_W_per_K']*(outside[i]-indoor)
        people=75*awake[i]+50*asleep[i]
        delivered=electric_heat+gas_heat
        net=envelope+ventilation+people+gains[i]+delivered-cooling
        end=indoor+60*net/p['thermal_capacity_J_per_K']
        if not np.isfinite(end):raise ValueError('Nonfinite indoor heat balance.')
        output[i]=[indoor,end,heat_electric,gas_aux,cooling_electric,delivered,electric_heat,gas_heat,cooling,
            envelope,people,gains[i],ventilation,heat_setpoint,cool_setpoint,cop_heat[i],cop_cool[i],
            np.nan if last_mean is None else last_mean]
        mode_values.append(s['seasonal_mode']);occupancy_values.append(occupancy)
        windows[i]=s['window_open'];heating_flags[i]=s['heating_on'];cooling_flags[i]=s['cooling_on']
        if last_mean is None and day>'2015-01-07':history_missing[i]=True
        s['indoor_C']=end;s['day_temperature_sum_C']+=float(outside[i]);s['day_temperature_minutes']+=1
    s['next_timestamp_utc']=str(times[-1]+pd.Timedelta(minutes=1))
    frame=pd.DataFrame(output,columns=columns,index=times)
    frame.index.name='timestamp_utc'
    frame['window_open']=windows;frame['seasonal_mode']=mode_values;frame['occupancy_state']=occupancy_values
    frame['heating_on']=heating_flags;frame['cooling_on']=cooling_flags
    frame['window_ventilation_missing_inputs']=ventilation_missing
    frame['seasonal_history_missing']=history_missing
    frame.attrs.update(parameters=p,workbook_source=json.loads(_SOURCE.read_text()) if _SOURCE.exists() else None,
        complete_seasonal_checks=mode_checks,incomplete_seasonal_checks=incomplete_mode_checks,
        limitations=['Gas thermal output is not fuel consumption; no unconfirmed combustion efficiency is applied.',
            'No fireplace, portable-AC, or non-dual supplemental implementation is used by the six-home pilot.',
            'If wind or exact adult morning-close events are missing, open-window status is recorded with zero additional ventilation heat flow.',
            'At/below gas changeover follows the recorded HUE1 convention, extended consistently to the confirmed-2C dual systems.'])
    #Store the current day mean too, so a split continuation retains diagnostics.
    s['last_7day_outdoor_mean_C']=last_mean
    return frame,s
