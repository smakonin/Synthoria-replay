"""Independently check the published fixed-clock Faux Mill CSVs against the civil trace."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

SAWMILL = Path(__file__).resolve().parents[1]
SOURCE = SAWMILL/'Generated'/'faux-mill-minute-2015-2017.csv.gz'


def check(folder):
    steps = 1440 * 14
    legacy = pd.read_csv(SOURCE, chunksize=steps)
    fixed = pd.read_csv(folder/'faux-mill-minute.csv', chunksize=steps)
    intervals = pd.read_csv(folder/'faux-mill-quarter-hour-energy.csv', chunksize=steps//15)
    total_error = pump_error = water_error = quarter_error = prior_volume = 0.
    count = local_dates = 0
    annual = {}
    for old, new, energy in zip(legacy, fixed, intervals, strict=True):
        if len(old) != len(new) or len(new) != 15*len(energy) or len(new) % 1440:
            raise ValueError('Mismatched interval coverage')
        # UTC and fixed timestamps have independent strictly regular references,
        # including on the weekend of a historical clock change.
        utc = pd.date_range('2015-01-01 08:00Z', periods=len(new),freq='min') + pd.Timedelta(minutes=count)
        fixed_local = utc.tz_localize(None) - pd.Timedelta(hours=8)
        if not np.array_equal(utc.strftime('%Y-%m-%dT%H:%M:%SZ'), new.timestamp_utc):
            raise ValueError('Incorrect interval starts')
        if not np.array_equal(fixed_local.strftime('%Y-%m-%d %H:%M:%S-08:00'), new.datetime_local):
            raise ValueError('Incorrect standard-time labels')
        if not np.array_equal(new.kilns_kw, old.kilns_kw):
            raise ValueError('Elapsed kiln cycle changed')
        components = [name for name in new.columns if name.endswith('_kw') and name != 'total_kw']
        total_error = max(total_error, float(np.abs(new[components].sum(axis=1)-new.total_kw).max()))
        expected_kw = new.mill_river_l * 9.80665 * 25 / (60000 * .70)
        pump_error = max(pump_error, float(np.abs(expected_kw-new.river_pump_kw).max()))
        expected_volume = prior_volume + new.mill_river_l.cumsum() / 1000
        water_error = max(water_error, float(np.abs(expected_volume-new.mill_meter_m3).max()))
        prior_volume = float(new.mill_meter_m3.iloc[-1])
        for name in [*components, 'total_kw']:
            calculated = new[name].to_numpy().reshape(-1,15).sum(axis=1)/60
            quarter_error = max(quarter_error,float(np.abs(calculated-energy[name.replace('_kw','_kwh')]).max()))
        for year, group in new.groupby(fixed_local.year):
            tot = annual.setdefault(str(year), {'electricity_kwh':0., 'river_m3':0.})
            tot['electricity_kwh'] += float(group.total_kw.sum()/60)
            tot['river_m3'] += float(group.mill_river_l.sum()/1000)
        count += len(new)
        local_dates += len(new)//1440
    if (count != 1578240 or local_dates != 1096 or prior_volume != 1500 or
            max(total_error, pump_error, water_error, quarter_error) > 1.e-7 or
            any(abs(r['electricity_kwh']-451600) > 1.e-5 or abs(r['river_m3']-500) > 1.e-8
                for r in annual.values())):
        raise ValueError('Meter balance, hydraulic closure or annual totals differ')
    return dict(minutes=count, local_days=local_dates, quarter_hours=count//15, annual=annual,
                max_component_sum_error_kw=total_error, max_hydraulic_pump_error_kw=pump_error,
                max_cumulative_water_error_m3=water_error, max_quarter_energy_error_kwh=quarter_error,
                kiln_equality='all published minute samples checked')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=SAWMILL.parent/'final_dataset/facilities-fixed')
    args = parser.parse_args()
    result = check(args.output_dir)
    (args.output_dir/'faux-mill-fixed-independent-checks.json').write_text(json.dumps(result, indent=2)+'\n')
    print(result)
