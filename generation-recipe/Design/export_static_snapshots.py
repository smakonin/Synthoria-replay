"""Solve two historical planning instants with the final fixed-clock meter readings."""
import sys
import csv
import json
import numpy as np
import pandas as pd
from export_scenario_inputs import ROOT, RELEASE, OUT, clock, write
sys.path.insert(0, str(ROOT/'Substation'))
from verify_minute_engine import (read_network, table, HERE, STATION, primary_assignment,
                                  TransformerNetwork, registered_lines)


def selected(path, targets):
    with path.open('rb') as stream:
        header = next(csv.reader([stream.readline().decode()]))
        prefixes = tuple((s+',').encode() for s in targets)
        records = [dict(zip(header,next(csv.reader([line.decode()])))) for line in stream if line.startswith(prefixes)]
    assert len(records) == len(targets)
    return {r['timestamp_utc']:r for r in records}


def export():
    design = json.loads((HERE/'transformer-flow-summary.json').read_text())
    services, segments, volts, _ = read_network()
    ratings, params = [{r['transformer_id']:r for r in table(HERE/name)} for name in
                       ('service-transformer-ratings.csv','transformer-electrical-parameters.csv')]
    network = TransformerNetwork(services,segments,primary_assignment(ratings),volts,params,STATION)
    impedance,_ = registered_lines(segments)
    pf = np.array([float(ratings[s['transformer_id']]['import_power_factor']) for s in services])
    dates = {case:pd.Timestamp(t) for case,t in design['source_timestamps_utc'].items()}
    targets = [clock(t)['timestamp_utc'] for t in dates.values()]
    power,voltage = [selected(RELEASE/'west-hydro'/f'{stem}-2017.csv',targets) for stem in ('west-hydro-power','meter-voltages')]
    meters,summary = [],[]
    with pd.HDFStore(RELEASE/'synthoria.h5','r') as store:
        for case,t in dates.items():
            position = int((t-pd.Timestamp('2015-01-01T08:00Z')).total_seconds()/60)
            def kw(building,meter=1):
                row=store.select(f'/building{building}/elec/meter{meter}',start=position,stop=position+1)
                assert row.index[0]==t
                return float(row.iloc[0,0])/1000
            loads = []
            for s in services:
                home = s['customer_id']
                b = 7+int(home[5:]) if home.startswith('SYN-H') else {'SYN-EV01':2,'SYN-MILL01':3,'SYN-GAS01':1}[home]
                loads.append(kw(b))
            key = clock(t)['timestamp_utc']
            row = power[key]
            tap = int(float(row['tap_position']))
            ports = [kw(2,i) for i in range(2,6)]
            assert abs(sum(ports)-kw(2))<1e-5
            flow = network.solve(impedance,np.array(loads),pf,np.array(ports),tap*design['voltage_control']['step_pct'])
            values = flow['values']
            for s,load,v in zip(services,loads,values):
                entry = dict(**clock(t),design_case=case,meter_id=s['meter_id'],customer_id=s['customer_id'],signed_net_kw=load)
                for field,value in zip(('ln_min_v','ln_max_v','ll_min_v','ll_max_v'),v):
                    assert abs(value-float(voltage[key][s['meter_id']+'__'+field]))<1e-4
                    entry[field]=value
                meters.append(entry)
            source=flow['source_kva']
            assert abs(source.real-float(row['station_source_kw']))<1e-4 and abs(source.imag-float(row['station_source_kvar']))<1e-4
            summary.append(dict(**clock(t),design_case=case,tap_position=tap,customer_net_kw=sum(loads),
                                station_source_kw=source.real,station_source_kvar=source.imag,total_losses_kw=source.real-sum(loads)))
    assert len(meters)==118 and len(summary)==2
    write('static-snapshot-meters.csv',meters)
    write('static-snapshot-station.csv',summary)


if __name__=='__main__':
    OUT.mkdir(exist_ok=True)
    export()
