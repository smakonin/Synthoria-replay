"""Reconstruct every released laundry and dishwasher minute from the selected GAN waveforms."""
import argparse
import json
from pathlib import Path
from production_io import input_csv
import numpy as np
import pandas as pd
from appliance_schedule import manual_render
from generate_household_loads import banks,inputs

def check(source,output):
    bank=banks()['whole_cycle']
    report=[]
    for hid,rec in inputs().items():
        directory=source/hid[4:]/hid
        events=json.loads((directory/'appliances.json').read_text())
        frame=pd.read_csv(input_csv(directory/'minute.csv'),usecols=['washer_W','dryer_W','dishwasher_W','private_ev_W'])
        reference=manual_render(events,bank,range(len(frame)))
        actual=frame[['washer_W','dryer_W','dishwasher_W']].to_numpy()
        np.testing.assert_allclose(reference,actual,rtol=0,atol=1e-6)
        placed=[e for e in events if e['status']=='placed']
        starts={e['event_id']:e for e in placed}
        for event in placed:
            if event['channel']=='dryer':
                washer=starts[event['partner_event_id']]
                assert event['start_s']>=washer['start_s']+washer['reference_wave_seconds']
        sessions=json.loads((directory/'charging.json').read_text())
        total=frame.private_ev_W.sum()/60000
        np.testing.assert_allclose(total,sum(s['meter_kwh'] for s in sessions),rtol=0,atol=1e-5)
        assert frame.private_ev_W.max()<=1000*(rec['values']['Home charging (kW)'] or 0)+1e-6
        report.append(dict(home=hid,washer_starts=sum(e['channel']=='washer' for e in placed),
            dryer_starts=sum(e['channel']=='dryer' for e in placed),dishwasher_starts=sum(e['channel']=='dishwasher' for e in placed),
            max_native_waveform_difference_W=np.abs(reference-actual).max(),ev_charging_sessions=len(sessions),
            ev_charging_kWh=total))
    pd.DataFrame(report).to_csv(output,index=False)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source',type=Path)
    p.add_argument('output',type=Path)
    a=p.parse_args()
    check(a.source,a.output)
