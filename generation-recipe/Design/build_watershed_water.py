"""Build and audit the watershed CSV from released meters, parcel schedules and ECCC observations."""
from pathlib import Path
import gzip
import json
import numpy as np
import pandas as pd
from normalize_supporting_csvs import normalize_file

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'final_dataset'
OUT = DATA / 'cedar-creek-watershed'
N = 1096 * 1440
STEP = 30 * 1440
CCID = 'Community surface water'
PRIVATE = 'Private surface diversion'


def read(path, **kw):
    return pd.read_csv(DATA / path, **kw)


def check(a, b, tol=1e-5):
    np.testing.assert_allclose(a, b, rtol=0, atol=tol)


def main():
    parcels = pd.read_csv(ROOT / 'Design/proposed-parcel-lawn-areas.csv')
    home = parcels.assign(home=parcels.home_ids.str.split('|')).explode('home').set_index('home')
    assert home.index.is_unique and home.water_source.value_counts().to_dict() == {CCID:56}
    lawns = parcels[parcels.waters_lawn == 'yes'].set_index('parcel_id')
    assert len(lawns) == 41 and lawns.index.is_unique
    daily = read('household-utilities-daily.csv')
    daily['date'] = daily.datetime_local.str[:10]
    assert len(daily)==1096*56 and not daily.duplicated(['date','home_id']).any()
    assert (daily.water_supply == daily.home_id.map(home.water_source)).all()
    ledger = daily.groupby(['date','water_supply'])[['domestic_L','irrigation_L']].sum()
    weather = pd.read_csv(ROOT/'.private/precipitation-coverage/daily-observations.csv.gz',dtype={'CLIMATE_IDENTIFIER':str})
    airport = weather[weather.CLIMATE_IDENTIFIER=='1141455'].copy()
    airport.index = airport.LOCAL_DATE.str[:10]
    days = pd.date_range('2015-01-01', periods=1096).strftime('%Y-%m-%d')
    precip = airport.TOTAL_PRECIPITATION.reindex(days)
    estimates = read('cedar-creek-watershed/gap-estimates.csv')
    estimates = estimates[estimates.measurement=='measured_daily_precipitation_mm'].set_index('observation_date').estimate
    assert set(precip.index[precip.isna()]) == set(estimates.index) and len(estimates)==4
    daily_weather = pd.DataFrame({'observation_date':days,'observation_interval':'daily','station_name':'CASTLEGAR A','climate_id':'1141455','observed_total_precip_mm':precip.values,'observation_flag':airport.TOTAL_PRECIPITATION_FLAG.reindex(days).values,'estimated_total_precip_mm':estimates.reindex(days).values,'estimate_station':np.where(days.isin(estimates.index),'Warfield RCS (1148705)','')},index=days)
    def chunks(path, cols=None):
        return read(path,usecols=cols,chunksize=STEP)
    streams = [chunks('household-water-total-minute.csv'),chunks('lawn-water/parcel-minute-litres.csv.gz'),chunks('facilities-fixed/grasshoppers-water-gas-minute.csv.gz',['timestamp_utc','datetime_local','water_l']),chunks('facilities-fixed/faux-mill-minute.csv',['timestamp_utc','datetime_local','mill_river_l','mill_meter_m3'])]
    target = OUT/'watershed-water-use-minute.csv.gz'
    tmp = target.with_suffix('.part')
    meter = 0.
    cursor = 0
    with gzip.open(tmp,'wt',compresslevel=2) as f:
        for hh,lawn,gas,mill in zip(*streams,strict=True):
            count=len(hh)
            utc=pd.date_range(pd.Timestamp('2015-01-01 08:00',tz='UTC')+pd.Timedelta(minutes=cursor),periods=count,freq='min')
            local=utc.tz_convert('Etc/GMT+8').strftime('%Y-%m-%d %H:%M:%S-08:00')
            for frame in [hh,gas,mill]:
                assert np.array_equal(frame.datetime_local,local) and np.array_equal(frame.timestamp_utc,utc.strftime('%Y-%m-%dT%H:%M:%SZ'))
            assert np.array_equal(lawn.timestamp,local.str.replace(' ','T'))
            assert set(hh.columns[2:])==set(home.index) and set(lawn.columns[1:])==set(lawns.index)
            for values in [hh.iloc[:,2:],lawn.iloc[:,1:],gas.water_l,mill.mill_river_l]:
                assert np.isfinite(values).all().all() and (values>=0).all().all()
            dates=hh.datetime_local.str[:10]
            out=hh.iloc[:,:2].copy()
            for name,source in [('ccid',CCID),('private_streams',PRIVATE)]:
                gross=hh[home.index[home.water_source==source]].sum(axis=1)
                irr=lawn[lawns.index[lawns.water_source==source]].sum(axis=1)
                dom=gross-irr
                assert dom.min()>=-1e-8
                for series,col in [(dom,'domestic_L'),(irr,'irrigation_L')]:
                    sums=series.groupby(dates).sum()
                    check(sums,ledger[col].reindex([(day, source) for day in sums.index], fill_value=0).values)
                out[name+'_domestic_l']=dom.clip(lower=0)
                out[name+'_lawn_l']=irr
                out[name+'_withdrawal_l']=gross
            out['ccid_distribution_loss_l']=0
            out['grasshoppers_water_l']=gas.water_l
            out['ccid_withdrawal_l'] += out.grasshoppers_water_l + out.ccid_distribution_loss_l
            out['faux_mill_cedar_river_l']=mill.mill_river_l
            check(meter+mill.mill_river_l.cumsum()/1000,mill.mill_meter_m3)
            meter=mill.mill_meter_m3.iloc[-1]
            out['township_total_l']=out.ccid_withdrawal_l+out.private_streams_withdrawal_l+mill.mill_river_l
            check(out.township_total_l,hh.iloc[:,2:].sum(axis=1)+gas.water_l+mill.mill_river_l)
            out=pd.concat([out,daily_weather.loc[dates].set_axis(out.index)],axis=1)
            out.to_csv(f,index=False,header=cursor==0,float_format='%.10f')
            cursor+=count
    assert cursor==N
    # Read back the written file, verify minute balances and compare annual facility totals to their source checks.
    annual=[]
    for frame in pd.read_csv(tmp,compression='gzip',chunksize=STEP,low_memory=False):
        check(frame.ccid_withdrawal_l,frame.ccid_domestic_l+frame.ccid_lawn_l+frame.grasshoppers_water_l+frame.ccid_distribution_loss_l)
        check(frame.private_streams_withdrawal_l,frame.private_streams_domestic_l+frame.private_streams_lawn_l)
        check(frame.township_total_l,frame[['ccid_withdrawal_l','private_streams_withdrawal_l','faux_mill_cedar_river_l']].sum(axis=1))
        annual.append(frame.filter(regex='_l$').groupby(frame.datetime_local.str[:4]).sum())
    summary=pd.concat(annual).groupby(level=0).sum()
    for filename,field,column in [('grasshoppers-water-gas-validation.json','water_m3','grasshoppers_water_l'),('faux-mill-fixed-validation.json','river_m3','faux_mill_cedar_river_l')]:
        report=json.loads((DATA/'facilities-fixed'/filename).read_text())
        check(summary[column]/1000,[report['annual'][y][field] for y in summary.index],0.00051)
    check(summary[['ccid_lawn_l','private_streams_lawn_l']].sum().sum(),read('lawn-water/sprinkling-events.csv').litres.sum())
    tmp.replace(target)
    summary.to_csv(OUT/'annual-water-balance-litres.csv',index_label='year',float_format='%.6f')
    normalize_file(OUT/'annual-water-balance-litres.csv',
                   'cedar-creek-watershed/annual-water-balance-litres.csv')
    from ccid_intake_operations import publish
    publish(OUT)
    print(summary.sum().to_string())


if __name__=='__main__':
    main()
