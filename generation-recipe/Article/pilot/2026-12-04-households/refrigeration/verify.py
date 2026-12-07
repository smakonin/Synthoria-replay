"""Check absolute-time replay, inventory, units and fitted-model selection."""
from pathlib import Path
import hashlib
import json
import sys
import time
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT.parent))
from refrigeration.refrigeration import refrigeration,clear_cache,MINUTES

params=json.loads((ROOT/'parameters.json').read_text())
protocol=json.loads((ROOT/'protocol.json').read_text())
comparison=json.loads((ROOT/'model-comparison.json').read_text())
assert hashlib.sha256((ROOT/'refrigeration.py').read_bytes()).hexdigest()==protocol['generator_sha256']
for device,p in params.items():
    assert hashlib.sha256((ROOT/p['library_file']).read_bytes()).hexdigest()==p['library_sha256']
    with np.load(ROOT/p['library_file'],allow_pickle=False) as z:
        assert int(z['sample_period_seconds'])==60
        assert z['offsets'][0]==0 and z['offsets'][-1]==len(z['watts'])
        assert (np.diff(z['offsets'])>0).all()
        assert np.isfinite(z['watts']).all() and (z['watts']>=0).all()
    for arm in comparison[device].values():
        for e in arm['evaluations']:
            assert abs(e['score']-np.mean(list(e['metrics'].values())))<1e-12
        assert abs(arm['mean_score']-np.mean([e['score'] for e in arm['evaluations']]))<1e-12
    assert comparison[device]['empirical_complete_cycle']['mean_score']<=.95*comparison[device]['two_state_control']['mean_score']
    assert p['selected_model']=='empirical_complete_cycle'

homes=json.loads((ROOT.parent/'inputs-audit-households.json').read_text())['homes']
home=homes['SYN-H05']['values'];clear_cache()
times=pd.date_range('2017-07-03T08:00:00Z',periods=10080,freq='min')
started=time.perf_counter();whole=refrigeration(home,times,7);cold_seconds=time.perf_counter()-started
parts=[refrigeration(home,times[:1731],7),refrigeration(home,times[1731:8320],7),refrigeration(home,times[8320:],7)]
for key in ['fridge_W','freezer_W']:
    assert np.array_equal(whole[key],np.concatenate([x[key] for x in parts]))
    assert np.isfinite(whole[key]).all() and (whole[key]>=0).all()
    assert np.array_equal(whole[key],refrigeration(home,times,7)[key])
    assert not np.array_equal(whole[key],refrigeration(home,times,17)[key])
    assert whole[key].mean()>0
    energy=whole[key].sum()/60000
    assert abs(energy-whole[key].mean()*len(times)/60000)<1e-12
#A query before the cached week cannot disturb the later absolute-time series.
refrigeration(home,pd.date_range('2015-01-01T08Z',periods=75,freq='min'),7)
assert np.array_equal(whole['fridge_W'],refrigeration(home,times,7)['fridge_W'])
home_zero=homes['SYN-H03']['values']
assert np.array_equal(refrigeration(home_zero,times[:100],7)['freezer_W'],np.zeros(100))
other=dict(home);other['Synthoria home ID']='SYN-H05-identity-check'
assert not np.array_equal(whole['fridge_W'],refrigeration(other,times,7)['fridge_W'])
assert MINUTES==1578240
report=dict(status='pass',checks=['native60s library validity and hashes',
    'heldout score arithmetic and frozen5pct selection rule',
    'absolute-time three-chunk replay is bit-identical','earlier queries do not reset later phase',
    'repeat seed replay; distinct seeds and stable home IDs produce distinct measured-cycle sequences',
    'zero freezer inventory produces exactly zero demand','power finite/nonnegative and W-minute-to-kWh conversion'],
    cold_two_device_three_year_timeline_build_seconds=cold_seconds,
    example_week=dict(fridge_kwh=float(whole['fridge_W'].sum()/60000),freezer_kwh=float(whole['freezer_W'].sum()/60000)),
    generator_sha256=protocol['generator_sha256'],parameters_sha256=hashlib.sha256((ROOT/'parameters.json').read_bytes()).hexdigest(),
    scope='Reproducibility and implementation checks, not independent population validation.')
(ROOT/'verification.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
