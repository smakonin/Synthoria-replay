"""Independent full CSV readback of the seven 56-home utility time series."""
from pathlib import Path
import csv
import hashlib
import json

import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[2]
RUN=ROOT/'.private/township-utilities-run'
FINAL=ROOT/'final_dataset'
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
            times=pd.date_range('2015-01-01T08:00:00Z',periods=len(frame),freq='min')+pd.Timedelta(minutes=pos)
            assert np.array_equal(frame.timestamp_utc.to_numpy(),times.strftime('%Y-%m-%dT%H:%M:%SZ').to_numpy())
            local=(times.tz_localize(None)-pd.Timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S-08:00').to_numpy()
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
    report={'home_count':56,'wide_files':len(FILES),'minute_rows_per_file':N,'home_minute_intervals_per_field':N*56,
      'daily_home_rows':len(daily),'max_abs_pointwise_gas_balance_GJ':max_gas,
      'all_minute_and_daily_checks_pass':True,'files':evidence,'checker_sha256':sha(Path(__file__))}
    (FINAL/'household-utilities-csv-readback.json').write_text(json.dumps(report,indent=2)+'\n')
    return report


if __name__=='__main__':check()
