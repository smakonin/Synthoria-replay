"""Township weather for the minute household heat and PV balances."""
from functools import lru_cache
from pathlib import Path
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
PRECIP = HERE.parents[2]/'.private/precipitation-coverage'
START = pd.Timestamp('2015-01-01T08:00Z')


@lru_cache(maxsize=1)
def weather(days, seed):
    times = pd.date_range(START, periods=days*1440, freq='min')
    def hourly(file, field):
        raw = pd.read_csv(HERE/'weather'/file, usecols=['timestamp_utc',field])
        series = raw.set_index(pd.to_datetime(raw.timestamp_utc, utc=True))[field]
        result = series.reindex(times, method='ffill', tolerance=pd.Timedelta(minutes=59))
        if result.isna().any():
            raise ValueError(f'Missing {field}')
        return result
    temp = hourly('castlegar-hourly-2015-2017.csv','temperature').to_numpy()
    wind = hourly('castlegar-wind-hourly.csv','wind_speed_mps').shift().rolling(10,min_periods=1).mean().fillna(0).to_numpy()
    daily = pd.read_csv(PRECIP/'approved-daily-precipitation.csv')
    intervals = pd.read_csv(PRECIP/'gauge-interval-phase-audit.csv')
    donors = []
    for file in sorted(PRECIP.glob('storm-days-*.csv')):
        for row in pd.read_csv(file).query('status=="complete_phase_proxy"').itertuples():
            phase = 'snow' if row.qualified_snow_hours else 'rain'
            if row.qualified_snow_hours and row.qualified_rain_hours:
                continue
            hits = intervals[(intervals.station.astype(str)==str(row.station)) &
                (intervals.end_utc_inclusive>row.period_start_utc_exclusive) &
                (intervals.end_utc_inclusive<=row.period_end_utc_inclusive) &
                (intervals.phase_evidence==phase) & (intervals.status=='qualified')]
            weights = np.zeros(24)
            for hit in hits.itertuples():
                hour = int((pd.Timestamp(hit.start_utc_exclusive)-pd.Timestamp(row.period_start_utc_exclusive)).total_seconds()/3600)
                weights[hour] = hit.gauge_mm
            if weights.sum()>0:
                donors.append((pd.Timestamp(row.date_label),phase,row.daily_mm,weights/weights.sum(),row.station))
    amount = {p:np.full(len(times),np.nan) for p in ('rain','snow')}
    ledger = []
    for row in daily.itertuples():
        day = pd.Timestamp(row.date_label, tz='UTC')
        # Provisional Castlegar accumulation beginning 08:00 PST on date label.
        i = int((day+pd.Timedelta(hours=16)-START).total_seconds()/60)
        if i>=len(times):break
        for phase,total in [('snow',row.snow_cm),('rain',row.rain_mm)]:
            target = amount[phase][i:i+1440]
            if total==0:
                target[:]=0
                continue
            pool=[d for d in donors if d[1]==phase and d[0].month%12//3==day.month%12//3]
            donor=None
            if pool and pd.notna(total) and not row.station_substitution:
                if phase=='rain':
                    donor=min(pool,key=lambda d:abs(d[2]-total))
                else:
                    rng=np.random.default_rng([seed,day.toordinal()])
                    donor=pool[rng.integers(len(pool))]
                target[:]=np.repeat(donor[3]*total/60,60)[:len(target)]
            ledger.append(dict(date=row.date_label,phase=phase,total=total,
                timing='modelled' if donor else 'unknown',donor_station=donor[4] if donor else None,
                donor_date=str(donor[0].date()) if donor else None))
    obs=pd.read_csv(PRECIP/'hourly-observations.csv.gz',dtype={'CLIMATE_IDENTIFIER':str})
    obs=obs[obs.CLIMATE_IDENTIFIER=='1141456']
    desc=obs.WEATHER_ENG_DESC.fillna('').str.lower()
    dry=desc.str.fullmatch('clear|mainly clear|mostly cloudy|cloudy')
    wet=desc.str.contains('rain|snow|drizzle|shower|ice pellet')
    ar=pd.read_csv(PRECIP/'airport-reports.csv.gz')
    reports=pd.concat([pd.DataFrame({'time':pd.to_datetime(obs.UTC_DATE,utc=True),'wet':wet})[dry|wet],
        pd.DataFrame({'time':pd.to_datetime(ar.utc,utc=True),'wet':True})[(ar.rain_or_drizzle+ar.snow_or_snow_grains)>0]])
    flags=reports.groupby('time').wet.max().reindex(times)
    lastwet=pd.Series(np.where(flags.eq(True),np.arange(len(times)),-100)).cummax().to_numpy()
    lastdry=pd.Series(np.where(flags.eq(False),np.arange(len(times)),-101)).cummax().to_numpy()
    wet=((lastwet>lastdry)&(np.arange(len(times))-lastwet<60)) | ((amount['snow']>0)|(amount['rain']>0)) & ~flags.eq(False).to_numpy()
    return temp,wind,wet,flags.eq(False).to_numpy() & ~wet,amount['snow'],ledger
