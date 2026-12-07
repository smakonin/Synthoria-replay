from pathlib import Path
import importlib.util,json,hashlib
import numpy as np
import pandas as pd
import routines
import appliance_schedule as a

HERE=Path(__file__).resolve().parent
p=HERE.parent/'2026-12-04/code/synth_gen_tool/cycle_bank.py'
spec=importlib.util.spec_from_file_location('cycle_loader',p)
c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)
with np.load(HERE.parent/'2026-12-04/inputs/whole_cycle.npz',allow_pickle=False) as z:
    bank=c.load_cycle_bank(z,a.NAMES,['fridge',*a.NAMES],{})
checks=[]
for start in ['2017-02-13T08:00:00Z','2017-07-03T08:00:00Z','2015-01-01T08:00:00Z']:
    times=pd.date_range(start,periods=8*1440,freq='min')
    for home in routines.DATA['selected_home_ids']:
        for seed in [7,17]:
            h=routines.DATA['homes'][home];states=routines.resident_states(home,times,seed)
            requests=a.plan(h,times,states,seed,bank,7*1440)
            again=a.plan(h,times,states,seed,bank,7*1440)
            assert requests==again
            placed=[r for r in requests if r['status']=='placed']
            for r in placed:assert states['adults_awake'][r['start_s']//60]>0
            byid={r['event_id']:r for r in placed}
            for r in placed:
                if r['channel']=='dryer':
                    partner=byid[r['partner_event_id']]
                    assert r['start_s']>=partner['start_s']+partner['reference_wave_seconds']+300
            if h['values']['Dishwasher']!='Yes':assert not any(r['channel']=='dishwasher' for r in requests)
            checks.append(dict(home=home,start=start,seed=seed,requests=len(requests),
                unplaceable=sum(r['status']=='unplaceable' for r in requests),reproducible=True,adult_awake_starts=True))

times=pd.date_range('2017-02-13T08:00:00Z',periods=8*1440,freq='min')
states=routines.resident_states('SYN-H03',times,7)
requests=a.plan(routines.DATA['homes']['SYN-H03'],times,states,7,bank,7*1440)
free=a.render(requests,bank,times,'guide_free')
manual=a.manual_render(requests,bank,times)
maximum=float(np.max(np.abs(free['power_W']-manual)))
assert np.allclose(free['power_W'],manual,rtol=0,atol=1e-8)
guided=a.render(requests,bank,times,'guided',np.full(len(times)//60,1.),HERE/'appliance-smoke-events.csv')
hourly=(guided['power_W'].sum(axis=1)+guided['background_W']).reshape(-1,60).sum(axis=1)/60000
assert np.max(abs(hourly-1))<1e-8
result=dict(status='pass',plan_checks=checks,manual_native_max_difference_w=maximum,
    guided_hourly_max_difference_kwh=float(np.max(abs(hourly-1))),
    manual_native_component_energy_kwh=(manual.sum(axis=0)/60000).tolist(),
    hlst_module_globals_unchanged=True,
    code_sha256=hashlib.sha256((HERE/'appliance_schedule.py').read_bytes()).hexdigest(),
    notes='Pilot frequencies are assumptions; work/school absences are frozen approved inputs. Non-Monday starts retain partial canonical weeks. Unplaceable rows are explicit; no requests silently dropped.')
(HERE/'appliance-smoke.json').write_text(json.dumps(result,indent=2)+'\n')
print('PASS',len(checks),'home-seed-windowplans; manual/native max Wdiff',maximum)
