"""Publish the released-demand operating case of the CCID intake and tank model."""
import csv
import gzip
import hashlib
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
from normalize_supporting_csvs import normalize_file

OUT = Path(__file__).resolve().parents[1]/'final_dataset/cedar-creek-watershed'
NAME = 'watershed-water-use-minute.csv'
COLUMNS = ['ccid_raw_intake_l', 'ccid_treatment_loss_l', 'ccid_treated_inflow_l',
           'ccid_tank_end_m3', 'township_raw_withdrawal_l']
CAPACITY_L = 530_000
RECOVERY = 0.95


def publish(directory=OUT):
    with TemporaryDirectory(dir=directory) as tmp:
        stage = Path(tmp)
        stored = float(CAPACITY_L)
        with gzip.open(directory/(NAME+'.gz'),'rt') as source, (stage/NAME).open('w') as out:
            header = source.readline().rstrip().split(',')
            # Preserve original release fields verbatim, including flags and empty observations.
            if COLUMNS[0] in header:
                assert header[-len(COLUMNS):] == COLUMNS
                header = header[:-len(COLUMNS)]
            n = len(header)
            demand, mill, private, local = [header.index(k) for k in
                ['ccid_withdrawal_l','faux_mill_cedar_river_l','private_streams_withdrawal_l','datetime_local']]
            out.write(','.join(header+COLUMNS)+'\n')
            for line in source:
                fields = line.rstrip('\r\n').split(',')[:n]
                use = float(fields[demand])
                limit = 27 if 6<=int(fields[local][5:7])<=9 else 36
                raw = min(limit,(CAPACITY_L-stored+use)/RECOVERY)
                treated = RECOVERY*raw
                stored = min(CAPACITY_L,stored+treated-use)
                if stored < 0:
                    raise ValueError('Unmet demand at '+fields[local])
                total = raw+float(fields[mill])+float(fields[private])
                out.write(','.join(fields)+f',{raw:.10f},{raw-treated:.10f},{treated:.10f},{stored/1000:.12f},{total:.10f}\n')
        verify(stage, directory)
        with (stage/NAME).open('rb') as src, gzip.open(stage/(NAME+'.gz'),'wb',compresslevel=2) as dst:
            shutil.copyfileobj(src,dst)
        with (stage/NAME).open('rb') as plain,gzip.open(stage/(NAME+'.gz'),'rb') as compressed:
            assert hashlib.file_digest(plain,'sha256').digest()==hashlib.file_digest(compressed,'sha256').digest()
        for name in [NAME,NAME+'.gz','intake-operations-annual.csv']:
            (stage/name).replace(directory/name)


def verify(stage, directory):
    years = pd.read_csv(directory/'intake-storage-scenarios.csv').query("scenario == 'released_demand_dry_supply'").set_index('year')
    totals = []
    cursor = 0
    opening = 530.
    for frame in pd.read_csv(stage/NAME,usecols=COLUMNS+['timestamp_utc','datetime_local','ccid_withdrawal_l','ccid_domestic_l','ccid_lawn_l','ccid_distribution_loss_l','grasshoppers_water_l','faux_mill_cedar_river_l','private_streams_withdrawal_l'],chunksize=43200):
        clock = pd.date_range(pd.Timestamp('2015-01-01',tz='Etc/GMT+8')+pd.Timedelta(minutes=cursor),periods=len(frame),freq='min')
        assert (pd.to_datetime(frame.timestamp_utc,utc=True)==clock).all()
        assert (pd.to_datetime(frame.datetime_local,utc=True)==clock).all() and frame.datetime_local.str.endswith('-08:00').all()
        cursor+=len(frame)
        raw,loss,treated,level,town = (frame[c].to_numpy() for c in COLUMNS)
        assert np.isfinite(frame[COLUMNS].to_numpy()).all() and (frame[COLUMNS]>=0).all().all()
        assert (level<=530).all() and (raw<=np.where((clock.month>=6)&(clock.month<=9),27,36)).all()
        start = np.r_[opening,level[:-1]]
        opening = level[-1]
        demand = frame.ccid_withdrawal_l
        err = raw-loss-demand-1000*(level-start)
        assert np.max(np.abs(err))<1e-7
        for a,b in [(raw,loss+treated),(loss,0.05*raw),(town,raw+frame.faux_mill_cedar_river_l+frame.private_streams_withdrawal_l),
                    (demand,frame.ccid_domestic_l+frame.ccid_lawn_l+frame.grasshoppers_water_l+frame.ccid_distribution_loss_l)]:
            np.testing.assert_allclose(a,b,rtol=0,atol=1e-7)
        part=pd.DataFrame(dict(raw_m3=raw/1000,loss_m3=loss/1000,treated_m3=treated/1000,delivered_m3=demand.to_numpy()/1000,
                               tank_start_m3=start,tank_end_m3=level,min_tank_m3=level,max_abs_balance_error_l=np.abs(err)))
        totals.append(part.groupby(clock.year).agg(AGG))
    assert cursor==1578240
    total=pd.concat(totals).groupby(level=0).agg(AGG)
    np.testing.assert_allclose(total.min_tank_m3,years.minimum_stored_m3,rtol=0,atol=1e-6)
    np.testing.assert_allclose(total.delivered_m3,years.demand_m3,rtol=0,atol=1e-6)
    np.testing.assert_allclose(total.raw_m3-total.loss_m3-total.delivered_m3,total.tank_end_m3-total.tank_start_m3,rtol=0,atol=1e-6)
    total.to_csv(stage/'intake-operations-annual.csv',index_label='year',float_format='%.10f')
    normalize_file(stage/'intake-operations-annual.csv',
                   'cedar-creek-watershed/intake-operations-annual.csv')


AGG = dict(raw_m3='sum',loss_m3='sum',treated_m3='sum',delivered_m3='sum',tank_start_m3='first',
           tank_end_m3='last',min_tank_m3='min',max_abs_balance_error_l='max')

if __name__=='__main__':
    publish()
