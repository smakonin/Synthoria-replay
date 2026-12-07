"""Independent full CSV readback of the seven 56-home utility time series."""
from pathlib import Path
import csv
import hashlib
import json

import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[2]
RUN=ROOT/'.private/stratified-utilities-run'
FINAL=RUN/'release-staging'
N=1096*1440
HOMES=[f'SYN-H{i:02d}' for i in range(1,57)]
FILES={
 'household-water-total-minute.csv':'water_total',
 'household-water-tank-withdrawal-minute.csv':'tank_draw',
 'household-gas-total-minute.csv':'gas_total',
 'household-gas-space-heating-minute.csv':'gas_space',
 'household-gas-water-heating-minute.csv':'gas_dhw',
 'household-gas-cooking-minute.csv':'gas_cooking',
 'household-gas-useful-heat-minute.csv':'useful_heat'}


def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def expected_clocks(indices):
    # Explicit units avoid the slow generic-unit pandas/NumPy conversion path.
    if not len(indices):return np.empty(0,dtype='U20'),np.empty(0,dtype='U25')
    utc=np.datetime64('2015-01-01T08:00:00','s')+np.asarray(indices,dtype='int64')*np.timedelta64(60,'s')
    local=utc-np.timedelta64(28800,'s')
    return (np.char.add(np.datetime_as_string(utc,unit='s'),'Z'),
      np.char.add(np.char.replace(np.datetime_as_string(local,unit='s'),'T',' '),'-08:00'))


def check():
    evidence=[]
    for name,key in FILES.items():
        path=FINAL/name
        expected=np.load(RUN/'export-arrays'/(key+'.npy'),mmap_mode='r')
        assert expected.shape==(N,56)
        total=np.zeros(56);pos=0;maximum=0.
        for frame in pd.read_csv(path,chunksize=32000):
            assert frame.columns.to_list()==['timestamp_utc','datetime_local']+HOMES
            end=pos+len(frame);assert end<=N
            utc,local=expected_clocks(np.arange(pos,end))
            assert np.array_equal(frame.timestamp_utc.to_numpy(),utc)
            assert np.array_equal(frame.datetime_local.to_numpy(),local)
            actual=frame[HOMES].to_numpy()
            assert np.isfinite(actual).all() and (actual>=0).all()
            error=float(np.max(np.abs(actual-expected[pos:end])))
            tolerance=1e-8 if key=='useful_heat' else 1e-10 if key.startswith('water') or key=='tank_draw' else 1e-14
            assert error<tolerance,(name,error,pos)
            maximum=max(maximum,error);total+=actual.sum(axis=0);pos=end
        assert pos==N
        expected_sum=np.asarray(expected).sum(axis=0)
        assert np.allclose(total,expected_sum,rtol=2e-11,atol=1e-6)
        item={'path':name,'rows':pos,'home_columns':56,'every_value_checked':True,
              'all_UTC_and_fixed_local_timestamps_checked':True,'max_abs_rounding_error':maximum,
              'integrals_per_home':{h:float(v) for h,v in zip(HOMES,total)},'sha256':sha(path)}
        evidence.append(item);print('Read back',name,maximum,flush=True)
    # Pointwise balance over all homes and minutes, independently of daily summaries.
    arrays={k:np.load(RUN/'export-arrays'/(k+'.npy'),mmap_mode='r') for k in ['gas_total','gas_space','gas_dhw','gas_cooking','water_total','tank_draw']}
    max_gas=0.
    for a in range(0,N,32000):
        b=min(N,a+32000)
        residual=arrays['gas_total'][a:b]-arrays['gas_space'][a:b]-arrays['gas_dhw'][a:b]-arrays['gas_cooking'][a:b]
        max_gas=max(max_gas,float(np.max(np.abs(residual))))
        assert max_gas<1e-14
        assert np.all(arrays['tank_draw'][a:b]<=arrays['water_total'][a:b]+1e-8)
    daily=pd.read_csv(FINAL/'household-utilities-daily.csv')
    assert len(daily)==1096*56
    assert not daily.duplicated(['timestamp_utc','home_id']).any()
    assert set(daily.home_id)==set(HOMES)
    for h,group in daily.groupby('home_id'):
        assert len(group)==1096
        i=HOMES.index(h)
        assert np.allclose(group['total_water_L'],arrays['water_total'][:,i].reshape(1096,1440).sum(axis=1),atol=1e-7)
        assert np.allclose(group['total_gas_GJ'],arrays['gas_total'][:,i].reshape(1096,1440).sum(axis=1),atol=1e-10)
    # Daily full-node checkpoints include the final endpoint, which is a state
    # record and must not be counted as an extra consumption interval.
    nodes=pd.read_csv(FINAL/'household-water-heater-node-checkpoints.csv')
    assert len(nodes)==1097*56 and not nodes.duplicated(['timestamp_utc','home_id']).any()
    assert nodes.columns[:2].tolist()==['timestamp_utc','datetime_local']
    exceptions=pd.read_csv(FINAL/'household-water-heater-exceptions.csv')
    assert exceptions.columns[:2].tolist()==['timestamp_utc','datetime_local']
    assert not exceptions.duplicated(['timestamp_utc','home_id']).any()
    exception_rows=0;maximum_node_error=0.
    for h in HOMES:
        folder=RUN/'homes'/h
        checkpoint=pd.read_csv(folder/'water-heater-node-checkpoints.csv')
        group=nodes[nodes.home_id==h].reset_index(drop=True)
        assert len(group)==1097
        for key in ['timestamp_utc','datetime_local','home_id','minute_index','burner_state']:
            assert np.array_equal(group[key],checkpoint[key]),(h,key)
        cols=[f'node{i:02d}_C' for i in range(40)]
        error=float(np.max(np.abs(group[cols].to_numpy()-checkpoint[cols].to_numpy())))
        assert error<1e-10,(h,error)
        maximum_node_error=max(maximum_node_error,error)
        e=exceptions[exceptions.home_id==h].reset_index(drop=True)
        with np.load(folder/'gas-results.npz') as g,np.load(folder/'water-request-minute.npz') as w:
            idx=np.flatnonzero(g['warm40_target_missed']|g['washer30_target_missed']|g['tank_draw_over_capacity'])
            assert len(idx)==len(e),(h,len(idx),len(e))
            utc,local=expected_clocks(idx)
            assert np.array_equal(e.timestamp_utc,utc)
            assert np.array_equal(e.datetime_local,local)
            for key in e.columns[3:]:
                if key in ['requested40_L','requested30_L']:
                    expected=w['warm40_L' if key=='requested40_L' else 'washer30_L'][idx]
                elif key.startswith('deficit'):
                    expected=g[key.replace('_kWh','_L_K')][idx]*4.186/3600
                else:expected=g[key][idx]
                actual=e[key].to_numpy()
                assert np.allclose(actual,expected,atol=1e-10,rtol=1e-12,equal_nan=True),(h,key)
        exception_rows+=len(e)
    report={'home_count':56,'wide_files':len(FILES),'minute_rows_per_file':N,'home_minute_intervals_per_field':N*56,
      'daily_home_rows':len(daily),'max_abs_pointwise_gas_balance_GJ':max_gas,
      'all_minute_and_daily_checks_pass':True,'files':evidence,
      'checkpoint_rows':len(nodes),'max_abs_checkpoint_rounding_error_C':maximum_node_error,
      'exception_rows_all_values_and_timestamps_checked':exception_rows,
      'thermal_semantics':'Distinct mean/outlet/sensor; any-substep flags and fractional durations, not legacy mixed-model flags.',
      'checker_sha256':sha(Path(__file__))}
    (FINAL/'household-utilities-csv-readback.json').write_text(json.dumps(report,indent=2)+'\n')
    return report


if __name__=='__main__':check()
