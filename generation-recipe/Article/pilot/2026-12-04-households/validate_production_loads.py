"""Independent readback checks on the saved production-channel files and ledgers."""
import argparse
from collections import Counter
import csv
from datetime import date, timedelta
import json
from pathlib import Path
from production_io import input_csv

import numpy as np
import pandas as pd
from generate_household_loads import inputs, SEED, START, RELEASE, explicit_loads, banks
from production_activity import resident_days
from production_travel import CAPTURES, capture, render_ev


def check(path):
    homes=inputs()
    reports=[]
    for hid,rec in homes.items():
        v=rec['values']
        folder=path/hid
        f=pd.read_csv(input_csv(folder/'minute.csv'))
        times=pd.DatetimeIndex(pd.to_datetime(f.timestamp_utc,utc=True))
        assert times[0]==pd.Timestamp('2015-01-01T08:00Z')
        assert (times==pd.to_datetime(f.datetime_local,utc=True)).all()
        assert (times[1:]-times[:-1]==pd.Timedelta(minutes=1)).all()
        n=len(f)
        power=f.filter(regex='_W$')
        assert np.isfinite(power).all().all() and power.drop(columns=['net_meter_W','window_heat_W'],errors='ignore').min().min()>=0
        electric=power[['fridge_W','freezer_W','washer_W','dryer_W','dishwasher_W','indoor_lighting_W','outdoor_lighting_W','electronics_W','extra_workstation_W','electric_range_W','private_ev_W','other_plug_W']]
        assert np.allclose(electric.sum(axis=1),f.appliance_plug_ev_subtotal_W,atol=1e-5,rtol=0)
        ledger=lambda key:json.loads((folder/(key+'.json')).read_text())
        cycles=ledger('appliances')
        washers={e['event_id']:e for e in cycles if e['channel']=='washer'}
        dryers=[e for e in cycles if e['channel']=='dryer']
        for dryer in dryers:
            washer=washers[dryer['partner_event_id']]
            assert dryer['start_s']>=washer['start_s']+washer['reference_wave_seconds']
        for e in cycles:
            if e['status']=='unplaceable':assert e['channel']=='dishwasher'
        counts=Counter(e['event_id'].split('-laundry')[0] for e in washers.values())
        days=times.tz_convert('Etc/GMT+8').normalize()
        for day in days.unique():
            if day.weekday()==0 and day+timedelta(days=7)<=days[-1]+timedelta(days=1):
                k=counts[f'{hid}-{day.date()}']
                if v['Children']:assert k in (2,3)
                else:assert k==np.ceil(.75*(v['Adults']+v['Children']))
        if v['Dishwasher']!='Yes':assert not f.dishwasher_W.any()
        if 'Chest freezer: 0' in v['Other appliance details']:assert not f.freezer_W.any()
        assert f.fridge_W.any()
        meals=ledger('meals')
        expected=np.zeros(n)
        counts_by_meal={}
        for kind in ('breakfast','lunch','dinner'):
            es=sorted((e for e in meals if e['kind']==kind),key=lambda e:e['start'])
            counts_by_meal[kind]=len(es)
            for e in es:
                if kind=='dinner':assert e['range_on'] and 30<=e['end']-e['start']<=45
                elif kind=='lunch':assert 10<=e['end']-e['start']<=20
                else:assert e['end']-e['start']==10
                if e['range_on']:expected[e['start']:e['end']]=1
            if kind!='dinner':
                for i in range(0,len(es)-2,3):assert sum(e['range_on'] for e in es[i:i+3])==1
        assert np.array_equal(expected*(2000 if v['Cooking fuel']=='Electricity' else 0),f.electric_range_W)
        assert np.array_equal(expected*(3000 if v['Cooking fuel']!='Electricity' else 0),f.gas_range_input_W)
        basement=int('basement' in v['Other appliance details'].split('Pilot indoor lighting')[0].lower())
        heat=(f.fridge_W+basement*f.freezer_W+.8*f.washer_W+.15*f.dryer_W+.6*f.dishwasher_W+
              .4*(f.electric_range_W+f.gas_range_input_W)+f.indoor_lighting_W+f.electronics_W+
              f.extra_workstation_W+.5*f.other_plug_W)
        assert np.allclose(heat,f.indoor_sensible_gain_W,rtol=0,atol=1e-5)
        assert (f.electronics_W>=8).all() and f.outdoor_lighting_W.any()
        trips=ledger('trips');sessions=ledger('charging')
        if hid not in CAPTURES:
            assert not trips and not sessions and not f.private_ev_W.any()
        else:
            peak=v['Home charging (kW)']*1000
            assert 0<f.private_ev_W.max()<=peak+1e-6
            soc=v['EV usable capacity (kWh)']
            for trip,session in zip(trips,sessions):
                assert np.isclose(soc,trip['start_kwh'])
                assert np.isclose(sum(trip['legs']),trip['electric_km']+trip['gasoline_km'])
                if trip['kind']=='commute':assert trip['legs']==[v['Primary EV driver one-way on-site commute (km)']]*2
                if trip['kind']=='medical':assert trip['legs']==[29,2,29]
                if trip['kind']=='city':assert 50<=sum(trip['legs'])<=70
                if v['BEV count']:assert trip['gasoline_km']<1e-7
                assert not f.private_ev_W.iloc[trip['start']:trip['end']].any()
                soc-=trip['electric_km']*v['EV battery-side kWh/km']
                assert np.isclose(soc,trip['return_kwh'])
                meter=f.private_ev_W.iloc[session['start']:session['end']].sum()/60000
                assert np.isclose(meter,session['meter_kwh'])
                soc+=meter*v['EV battery-side kWh/km']/v['EV wall-side kWh/km']
                assert np.isclose(soc,session['end_kwh']) and -1e-7<=soc<=v['EV usable capacity (kWh)']+1e-7
            assert np.isclose(sum(x['meter_kwh'] for x in sessions),f.private_ev_W.sum()/60000)
        reports.append(dict(home=hid,minutes=n,washer_cycles=len(washers),dryer_cycles=len(dryers),
                  dishwasher_cycles=int(sum(e['channel']=='dishwasher' and e['status']=='placed' for e in cycles)),
                  ev_trips=len(trips),ev_kWh=float(f.private_ev_W.sum()/60000),**counts_by_meal))
    return reports


def extended_checks(directory):
    """Replay vehicle energy across year boundaries and check summer activities."""
    homes = inputs()
    fixtures = pd.read_csv(RELEASE/'household-lighting-fixtures.csv')
    report = dict(seed=SEED, vehicles={}, proxy_profiles={})
    summer = []
    july = [date(2017, 7, 3)+timedelta(days=i) for i in range(14)]
    for hid, rec in homes.items():
        fx = fixtures.loc[fixtures.home_id==hid].to_dict('records')
        frame, _, _, cycles, _, _, _ = explicit_loads(rec, fx, july, SEED, banks()['whole_cycle'])
        assert len(frame)==10080 and np.isfinite(frame).all().all() and frame.min().min()>=0
        assert frame.outdoor_lighting_W.any() and frame.indoor_lighting_W.any()
        assert frame.indoor_lighting_W.min()==0
        assert bool(frame.extra_workstation_W.any())==(hid=='SYN-H08')
        summer.append(dict(home=hid, minutes=len(frame),
                           indoor_light_kwh=frame.indoor_lighting_W.sum()/60000,
                           outdoor_light_kwh=frame.outdoor_lighting_W.sum()/60000,
                           extra_workstation_kwh=frame.extra_workstation_W.sum()/60000))
    days = [START+timedelta(days=i) for i in range(1096)]
    times = pd.date_range('2015-01-01T08:00Z', periods=len(days)*1440, freq='min')
    for hid in CAPTURES:
        rec = homes[hid]
        v = rec['values']
        *_, trips = resident_days(rec, days, SEED)
        power, trips, sessions = render_ev(v, times, trips)
        usable = v['EV usable capacity (kWh)']
        battery = v['EV battery-side kWh/km']
        wall = v['EV wall-side kWh/km']
        soc = usable
        assert len(trips)==len(sessions)
        for trip, session in zip(trips, sessions):
            assert np.isclose(soc, trip['start_kwh'])
            electric = min(sum(trip['legs']), soc/battery)
            assert np.isclose(electric, trip['electric_km'])
            soc -= electric*battery
            assert np.isclose(soc, trip['return_kwh'])
            assert not power[trip['start']:trip['end']].any()
            meter = power[session['start']:session['end']].sum()/60000
            assert np.isclose(meter, session['meter_kwh']) and meter<=session['requested_kwh']+1e-7
            soc += meter*battery/wall
            assert np.isclose(soc, session['end_kwh']) and -1e-7<=soc<=usable+1e-7
        assert 0<power.max()<=1000*v['Home charging (kW)']+1e-6
        report['vehicles'][hid] = dict(minutes=len(times), trips_by_kind=dict(Counter(t['kind'] for t in trips)),
            electric_km=sum(t['electric_km'] for t in trips), gasoline_km=sum(t['gasoline_km'] for t in trips),
            electricity_at_meter_kwh=power.sum()/60000, start_battery_kwh=usable,
            end_battery_kwh=sessions[-1]['end_kwh'], actual_peak_kw=round(power.max()/1000, 9))
        report['proxy_profiles'][hid] = dict(source_file=CAPTURES[hid][0], minutes=len(capture(hid)),
                                            cap_kw=v['Home charging (kW)'])
    (directory/'production-ev-validation.json').write_text(json.dumps(report, indent=2)+'\n')
    pd.DataFrame(summer).to_csv(directory/'production-summer-validation.csv',index=False)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path)
    parser.add_argument('--report',type=Path,required=True)
    parser.add_argument('--extended',action='store_true',help='Also validate summer appliance activity and all EVs through 2017.')
    args=parser.parse_args()
    data=check(args.output)
    with args.report.open('w',newline='') as out:
        writer=csv.DictWriter(out,fieldnames=data[0]);writer.writeheader();writer.writerows(data)
    print('Validated',len(data),'homes and',sum(x['minutes'] for x in data),'home-minutes')

    if args.extended:
        extended_checks(args.report.parent)
