"""Rebuild the West Hydro station sizing record from published inputs and HUE CSVs.

Python 3.10+, numpy, pandas and openpyxl. Run from any directory:
    python Substation/size_station_transformer.py --hue-dir /path/to/HUE
Pass --check to compare a fresh calculation with the archived JSON without writing.
The proxy is a transformer-planning input, not a generated residential dataset.
"""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RESULT = HERE / 'West Hydro transformer sizing.json'
ZONE = 'America/Vancouver'
POWER_FACTOR = 0.90
PLANNING_UTILIZATION = 0.80
LOSS_ALLOWANCE = 0.02
HOME_UPLIFT = 1.25
# Project design alternatives, not a catalogue of BC Hydro stock units.
NAMEPLATES_MVA = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 5.0)
FACILITIES = {
    'mill': ('Sawmill/Generated/faux-mill-minute-2015-2017.csv.gz', 'interval_start_utc', 'total_kw'),
    'grasshoppers': ('Gas Station/Generated/grasshoppers-minute.csv.gz', 'utc', 'station_kw'),
    'public_ev': ('Gas Station/Generated/public-ev-minute.csv.gz', 'utc', 'lot_kw'),
}
PLACEMENT = 'Maps/Draft 03/Synthoria Home Placement.csv'
WORKBOOK = 'Design/Synthoria Home Inputs.xlsx'
REGISTRY = 'Substation/feeder-customers.csv'


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def read_facilities(minutes):
    loads = {}
    sources = {}
    for name, (path, time_column, power_column) in FACILITIES.items():
        source = ROOT / path
        data = pd.read_csv(source, usecols=[time_column, power_column])
        utc = pd.DatetimeIndex(pd.to_datetime(data[time_column], utc=True, errors='raise'))
        if not utc.equals(minutes):
            raise ValueError(f'{path} does not cover the ordered three-year UTC minute grid')
        power = data[power_column].to_numpy(dtype=float)
        if not np.isfinite(power).all() or np.any(power < 0):
            raise ValueError(f'{path}: invalid import values')
        loads[name] = power
        sources[name] = {'file': path, 'sha256': sha256(source), 'time_column': time_column,
                         'power_column': power_column, 'rows': len(data)}
    return loads, sources


def proxy_for_donor(path, hours):
    """Retain direct hourly observations, then use a seasonal/weekday calendar wrap."""
    raw = pd.read_csv(path)
    hour_number = raw['hour']
    if not hour_number.between(0, 23).all() or not (hour_number == hour_number.astype(int)).all():
        raise ValueError(f'{path.name}: invalid local hour')
    stamps = pd.to_datetime(raw['date'], format='%Y-%m-%d') + pd.to_timedelta(hour_number, unit='h')
    energy = pd.Series(raw['energy_kWh'].to_numpy(dtype=float), index=stamps).dropna()
    if energy.empty or not np.isfinite(energy).all() or energy.min() < 0:
        raise ValueError(f'{path.name}: expected finite nonnegative HUE hourly energy')
    # HUE has unoffset civil-clock labels. Average repeated autumn wall hours and
    # reuse that hourly mean for the two occurrences on the target UTC timeline.
    donor = energy.groupby(level=0).mean()
    result = donor.reindex(hours).to_numpy()
    direct = int(np.isfinite(result).sum())
    # A multiple of 52 weeks retains weekday and local hour near the same season.
    max_days = max(abs((hours[-1] - donor.index.min()).days),
                   abs((donor.index.max() - hours[0]).days))
    for year_step in range(1, math.ceil(max_days / 364) + 1):
        for direction in (-1, 1):
            missing = np.flatnonzero(~np.isfinite(result))
            if not len(missing):
                break
            offsets = hours[missing] + pd.Timedelta(days=direction * 364 * year_step)
            result[missing] = donor.reindex(offsets).to_numpy()
    missing = np.flatnonzero(~np.isfinite(result))
    # Some short donors never cover a season. Select the closest available month
    # with the same local hour and weekday/weekend class, with the earlier month
    # number breaking equidistant ties. A high quantile avoids a zero-load fill.
    q90 = donor.groupby([donor.index.month, donor.index.dayofweek < 5, donor.index.hour]).quantile(.9)
    lookup = {}
    for month in range(1, 13):
        month_order = sorted(range(1, 13), key=lambda m: min((m-month) % 12, (month-m) % 12))
        for workday in (False, True):
            for h in range(24):
                for source_month in month_order:
                    key = (source_month, workday, h)
                    if key in q90.index:
                        lookup[month, workday, h] = q90[key]
                        break
    for index in missing:
        local = hours[index]
        result[index] = lookup[local.month, local.dayofweek < 5, local.hour]
    if not np.isfinite(result).all():
        raise ValueError(f'{path.name}: incomplete residential sizing proxy')
    return result, {'source_file': path.name, 'sha256': sha256(path), 'usable_source_rows': len(energy),
                    'missing_source_rows': len(raw) - len(energy), 'first_local_hour': str(donor.index.min()),
                    'last_local_hour': str(donor.index.max()), 'maximum_hourly_kw': float(energy.max()),
                    'target_direct_hours': direct, 'target_wrapped_hours': len(hours)-direct-len(missing),
                    'target_quantile_fallback_hours': len(missing)}


def residential_inputs(hue_dir, minutes):
    map_rows = pd.read_csv(ROOT / PLACEMENT)
    registry = pd.read_csv(ROOT / REGISTRY)
    homes = {f'SYN-H{n:02d}' for n in range(1, 57)}
    if len(map_rows) != 56 or set(map_rows.home_id) != homes:
        raise ValueError('Expected 56 distinct homes in placement register')
    if len(registry) != 59 or set(registry.loc[registry.feeder_id == 'F1', 'customer_id']) != {'SYN-MILL01'}:
        raise ValueError('Invalid number of billed services or F1 mill boundary')
    if set(registry.loc[registry.feeder_id == 'F2', 'customer_id']) != homes | {'SYN-GAS01', 'SYN-EV01'}:
        raise ValueError('Expected 56 homes and two separately billed commercial customers on F2')
    counts = Counter(map_rows.source_hue_home)
    if counts != Counter({i: 2 for i in range(1, 29)}):
        raise ValueError('Expected one baseline and one variant per HUE donor')
    equip = pd.read_excel(ROOT / WORKBOOK, sheet_name='Home Inputs', header=6)
    equip = equip[equip['Synthoria home ID'].isin(homes)]
    if len(equip) != 56 or set(equip['Synthoria home ID']) != homes:
        raise ValueError('Workbook IDs do not match placement')
    chargers = pd.to_numeric(equip['Home charging (kW)'], errors='raise').fillna(0)
    pv = pd.to_numeric(equip['PV size (kW DC)'], errors='raise').fillna(0)
    if (chargers < 0).any() or (pv < 0).any():
        raise ValueError('Unexpected negative household equipment capacity')
    h = minutes[::60].tz_convert(ZONE).tz_localize(None)
    power = np.zeros(len(h))
    donors = {}
    for donor_id, count in sorted(counts.items()):
        vals, evidence = proxy_for_donor(hue_dir / f'Residential_{donor_id}.csv', h)
        power += vals * count
        evidence['home_ids'] = sorted(map_rows.loc[map_rows.source_hue_home == donor_id, 'home_id'])
        donors[str(donor_id)] = evidence
    return np.repeat(power, 60), donors, float(chargers.sum()), float(pv.sum())


def at_peak(series, start, step_minutes, peak_key='station_kw'):
    """Use the first interval in a tie and report all contributors at that interval."""
    i = int(np.argmax(series[peak_key]))
    instant = start + pd.Timedelta(minutes=i * step_minutes)
    return {'utc': instant.isoformat(), 'local': instant.tz_convert(ZONE).isoformat(),
            **{k: round(float(v[i]), 6) for k, v in series.items()}}


def snapshot(facilities, homes, start, interval):
    sources = dict(facilities, homes=homes)
    if interval != 1:
        sources = {k: v.reshape(-1, interval).mean(axis=1) for k, v in sources.items()}
    parts = {f'{k}_kw': v for k, v in sources.items()}
    parts['F1_kw'] = sources['mill']
    parts['F2_kw'] = sources['grasshoppers'] + sources['public_ev'] + sources['homes']
    parts['station_kw'] = parts['F1_kw'] + parts['F2_kw']
    return {field: at_peak(parts, start, interval, field)
            for field in ('station_kw', 'F1_kw', 'F2_kw', 'homes_kw')}


def calculate(hue_dir):
    start = pd.Timestamp('2015-01-01', tz=ZONE).tz_convert('UTC')
    end = pd.Timestamp('2018-01-01', tz=ZONE).tz_convert('UTC')
    minutes = pd.date_range(start, end, freq='min', inclusive='left')
    facilities, facility_sources = read_facilities(minutes)
    homes, donors, private_ev, pv_kw_dc = residential_inputs(hue_dir, minutes)
    peaks = {str(t): snapshot(facilities, homes, start, t) for t in (1, 15)}
    three = {f'{name}_kw': values for name, values in facilities.items()}
    three['three_facilities_kw'] = sum(facilities.values())
    nonres = at_peak(three, start, 1, 'three_facilities_kw')
    # Keep unrounded values throughout rating arithmetic.
    highest_facilities = float(three['three_facilities_kw'].max())
    all_home_maxima = sum(v['maximum_hourly_kw'] * len(v['home_ids']) for v in donors.values())
    stressed_homes = HOME_UPLIFT * all_home_maxima + private_ev
    stress_kw = stressed_homes + highest_facilities
    stress_at_station_kw = stress_kw * (1 + LOSS_ALLOWANCE)

    def mva(pf):
        return stress_at_station_kw / (1000 * pf * PLANNING_UTILIZATION)

    requirement = mva(POWER_FACTOR)
    nameplate = next((size for size in NAMEPLATES_MVA if size >= requirement), None)
    if nameplate is None:
        raise ValueError(f'Project options do not cover {requirement:.3f} MVA')
    if peaks['1']['station_kw']['station_kw'] > stress_kw:
        raise ValueError('Sizing screen fails to cover chronological proxy peak')
    if abs(peaks['1']['station_kw']['station_kw'] - peaks['1']['station_kw']['F1_kw']
           - peaks['1']['station_kw']['F2_kw']) > 2e-6:
        raise ValueError('Coincident station demand does not reconcile to feeder contributions')
    requirements = {}
    for pf in (.85, .90, .95):
        requirements[f'{pf:.2f}'] = {'stress_load_mva': round(stress_at_station_kw / (1000*pf), 6),
                                    'required_nameplate_mva_at_target': round(mva(pf), 6),
                                    'percent_of_selected_nameplate': round(stress_at_station_kw / (10*pf*nameplate), 3)}
    proxy_kw = peaks['1']['station_kw']['station_kw']
    output = {
        'scope': 'West Hydro T1 scenario sizing at the supply to F1 and F2. Ratings are nominal continuous three-phase ratings.',
        'electrical_design': {'transmission_nominal_kv_ll': 60.0, 'feeder_nominal_kv_ll': {'F1': 24.94, 'F2': 24.94},
                              'transformer_nameplate_mva': nameplate},
        'references': {
            'residential_hourly_donors': 'https://doi.org/10.1016/j.dib.2019.103744',
            'BC_Hydro_60_to_25_kV_precedent': 'https://www.bchydro.com/news/press_centre/news_releases/2013/mobile-substation-powers-britannia-beach.html',
            'BC_Hydro_primary_voltage_levels_section_2_2': 'https://www.bchydro.com/content/dam/BCHydro/customer-portal/documents/distribution/standards/ds-dgi-requirements.pdf#page=8',
            'BC_Hydro_MVA_planning_section_2_1_1': 'https://www.bchydro.com/content/dam/BCHydro/customer-portal/documents/corporate/regulatory-planning-documents/transmission-planning/transmission-system-studies-guide.pdf#page=7',
            'BC_Hydro_billing_power_factor_context': 'https://app.bchydro.com/accounts-billing/rates-energy-use/electricity-rates/power-factor.html',
        },
        'time_basis': {'local_zone': ZONE, 'first_utc_inclusive': start.isoformat(), 'end_utc_exclusive': end.isoformat(),
                       'minute_rows': len(minutes), '15_minute_intervals': len(minutes)//15, 'target_hours': len(minutes)//60},
        'facility_sources': facility_sources,
        'other_project_inputs_sha256': {p: sha256(ROOT / p) for p in (PLACEMENT, WORKBOOK, REGISTRY)},
        'meter_accounting': 'F1 uses total_kw once, including river_pump_kw. F2 uses 56 home proxies, station_kw and lot_kw. The four public ports are already included in lot_kw.',
        'residential_proxy': {
            'basis': '28 HUE donor meters, each mapped to a baseline and one variant. Each pair uses the same observed hourly kWh as mean kW for that hour, conserving donor hourly energy and assuming full within-pair coincidence. These are not final home minute traces.',
            'clock_and_gaps': 'Use exact local dates and hour-start labels where available. Average repeated source wall-hour labels. For a missing target hour try the same weekday/time at successive -/+364-day offsets. If exhausted, use donor P90 for the same local hour and weekday/weekend class in the closest available calendar month (smaller month number breaks ties). Repeat the value over its 60 UTC minutes.',
            'target_home_hours_by_method': {k: sum(len(v['home_ids'])*v[k] for v in donors.values())
                                           for k in ('target_direct_hours','target_wrapped_hours','target_quantile_fallback_hours')},
            'source_archive': 'HUE/Residential_1.csv through HUE/Residential_28.csv (supply directory with --hue-dir)',
            'donors': donors,
        },
        'coincident_peaks_kw': {
            'basis': 'Timestamp-aligned customer-side scenarios. For 15 minutes use non-overlapping 15-minute means from the UTC start. The residential component is held constant within each donor hour.',
            'one_minute_mixed_resolution': peaks['1'], '15_minute_mean_mixed_resolution': peaks['15'],
            'peak_of_three_facilities_together': nonres,
        },
        'capacity_screen': {
            'basis': 'Conservative high-import screen. Combine the three facilities at their actual coincident scenario peak with all 56 source home maxima simultaneously. Multiply the residential sum by 1.25 to stress colder conditions and unobserved subhourly loads, then reserve full additional private charger draw. Do not sum the independent facility maxima.',
            'sum_of_56_individual_donor_hourly_maxima_kw': round(all_home_maxima, 6),
            'residential_multiplier': HOME_UPLIFT, 'private_charger_reserve_kw': round(private_ev, 6),
            'stressed_residential_kw': round(stressed_homes, 6), 'coincident_facilities_kw': round(highest_facilities, 6),
            'F1_kw': nonres['mill_kw'], 'F2_kw': round(stress_kw-nonres['mill_kw'], 6),
            'combined_customer_kw': round(stress_kw, 6), 'loss_allowance_fraction_of_customer_load': LOSS_ALLOWANCE,
            'station_design_kw': round(stress_at_station_kw, 6), 'assumed_common_lagging_power_factor': POWER_FACTOR,
            'design_apparent_mva': round(stress_at_station_kw / (1000*POWER_FACTOR), 6),
            'normal_loading_target_fraction': PLANNING_UTILIZATION, 'minimum_nameplate_mva_at_target': round(requirement, 6),
            'project_nameplate_candidates_mva': list(NAMEPLATES_MVA), 'selected_nameplate_mva': nameplate,
            'selected_rating_utilization_percent_at_design': requirements[f'{POWER_FACTOR:.2f}']['percent_of_selected_nameplate'],
            'minimum_nameplate_mva_at_target_using_only_coincident_proxy': round(proxy_kw*(1+LOSS_ALLOWANCE)/(1000*POWER_FACTOR*PLANNING_UTILIZATION),6),
            'power_factor_sensitivity': requirements,
        },
        'limitations': [
            'The direct scenario peak is a planning proxy. Historical residential donors are drawn from other BC climates. Some records are partial and their within-hour peaks are unobserved. The 25% uplift tests a scenario; it is not a calibrated cold-temperature model.',
            'All household EV charging is reserved in the stress scenario even if part is already embedded in a donor meter. The chronological proxy includes donor-meter behavior only.',
            f'No credit is taken for coincident PV or storage support. The home workbook totals {pv_kw_dc:g} kW DC of PV; coordinated net import/export and battery power remain to be checked with final minute traces.',
            'The 2% active-power allowance, common lagging PF, 80% target and candidate rating ladder are project assumptions. The sizing record does not assign transformer losses as measured channel values.',
            'The facility series are synthetic. Grasshoppers uses a California donor main-meter proxy and has unresolved fuel-pump/canopy boundaries. Recheck against the final 56-home traces, reactive power, extreme weather and agreed equipment assumptions.',
        ],
    }
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hue-dir', type=Path, required=True)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    result = json.dumps(calculate(args.hue_dir), indent=2, ensure_ascii=False, allow_nan=False) + '\n'
    if args.check:
        if result != RESULT.read_text(encoding='utf-8'):
            raise SystemExit('Rebuilt station sizing differs from the published record')
        print('Station sizing reproduces the archived JSON.')
    else:
        RESULT.write_text(result, encoding='utf-8')
        print(json.loads(result)['electrical_design'])


if __name__ == '__main__':
    main()
