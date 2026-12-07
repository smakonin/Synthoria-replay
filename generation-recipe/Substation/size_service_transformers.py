"""Size the 18 Synthoria service transformers from their assigned customers.

Requires numpy, pandas and openpyxl. From the project root:
    python3 Substation/size_service_transformers.py --hue-dir /path/to/HUE
Add --check to recompute and compare the released CSV without writing it.
The topology builders supply meter membership independently of the rated output.
"""
import argparse
import csv
import io
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

from build_f1_services import TRANSFORMER as MILL_TRANSFORMER
from build_f2_services import MAP, REGISTER, build_primary, build_services
from size_station_transformer import (
    HERE, HOME_UPLIFT, LOSS_ALLOWANCE, PLACEMENT, PLANNING_UTILIZATION,
    POWER_FACTOR, ROOT, WORKBOOK, ZONE, proxy_for_donor, read_facilities,
)

OUTPUT = HERE / 'service-transformer-ratings.csv'
PARAMETERS = HERE / 'transformer-electrical-parameters.csv'
RESIZE_RECORD = HERE / 'f2-transformer-resize.csv'
AS_BUILT = HERE / 'Archive' / 'DS21-before-F2-resize'
STATION_RECORD = HERE / 'West Hydro transformer sizing.json'
MILL_SENSITIVITY = ROOT / 'Sawmill/Generated/generation-validation.json'
GAS_UPLIFT = 1.25
EV_PORT_KW = 6.6
EV_POWER_FACTOR = 0.98
EV_PAIRS = ('AB', 'BC', 'CA', 'AB')
STORAGE_SENSITIVITY_PER_HOUR = 1.0
# Project candidate subsets of the BC Hydro service tables cited in the design notes.
# Commercial pole-bank ratings are the sum of three equal single-phase cans.
HOME_KVA = (25, 50, 75, 100)
COMMERCIAL_BANK_KVA = (30, 75, 150, 225)
MILL_PAD_KVA = (300, 500, 750, 1000)
CLASS_BY_SITE = {'SYN-MILL01': 'mill', 'SYN-GAS01': 'gas_station', 'SYN-EV01': 'public_ev'}


def service_membership():
    with REGISTER.open(newline='') as stream:
        register = list(csv.DictReader(stream))
    town = json.loads(MAP.read_text())['features']
    _, rows = build_services(town, build_primary(town), register)
    mill, = (row for row in register if row['feeder_id'] == 'F1')
    rows = [*rows, dict(feeder_id='F1', transformer_id=MILL_TRANSFORMER,
                        customer_id=mill['customer_id'], meter_id=mill['electric_meter_id'])]
    expected = Counter((r['feeder_id'], r['customer_id'], r['electric_meter_id']) for r in register)
    actual = Counter((r['feeder_id'], r['customer_id'], r['meter_id']) for r in rows)
    if len(rows) != 59 or len(expected) != 59 or actual != expected:
        raise ValueError('Service paths do not match all 59 registered customer meters')
    groups = defaultdict(list)
    for row in sorted(rows, key=lambda r: r['customer_id']):
        groups[row['transformer_id']].append(row)
    if len(groups) != 18:
        raise ValueError('Expected one mill, two public sites and 15 home transformer groups')
    return groups


def load_homes(hue_dir, minutes):
    placement = pd.read_csv(ROOT / PLACEMENT).set_index('home_id', verify_integrity=True)
    homes = {f'SYN-H{i:02}' for i in range(1, 57)}
    if set(placement.index) != homes or Counter(placement.source_hue_home) != Counter({i: 2 for i in range(1, 29)}):
        raise ValueError('Expected two homes per HUE donor in the placement register')
    equipment = pd.read_excel(ROOT / WORKBOOK, sheet_name='Home Inputs', header=6)
    equipment = equipment[equipment['Synthoria home ID'].isin(homes)].set_index('Synthoria home ID', verify_integrity=True)
    if set(equipment.index) != homes:
        raise ValueError('Missing equipment record for a home')
    cols = ['Home charging (kW)', 'PV size (kW DC)', 'Battery usable (kWh)']
    equipment = equipment[cols].apply(pd.to_numeric, errors='raise').fillna(0)
    if not np.isfinite(equipment).all().all() or (equipment < 0).any().any():
        raise ValueError('Unexpected residential equipment size')
    hours = minutes[::60].tz_convert(ZONE).tz_localize(None)
    proxies = {}
    maxima = {}
    for donor in sorted(placement.source_hue_home.unique()):
        hourly, evidence = proxy_for_donor(hue_dir / f'Residential_{donor}.csv', hours)
        for home in placement.index[placement.source_hue_home == donor]:
            proxies[home] = hourly
            maxima[home] = evidence['maximum_hourly_kw']
    return placement, equipment, proxies, maxima


def peak(power, start, interval_minutes):
    i = int(np.argmax(power))
    return float(power[i]), (start + pd.Timedelta(minutes=i * interval_minutes)).isoformat()


def calculate(hue_dir):
    design = json.loads(STATION_RECORD.read_text())['electrical_design']
    start = pd.Timestamp('2015-01-01', tz=ZONE).tz_convert('UTC')
    end = pd.Timestamp('2018-01-01', tz=ZONE).tz_convert('UTC')
    minutes = pd.date_range(start, end, freq='min', inclusive='left')
    facilities, _ = read_facilities(minutes)
    placement, equipment, proxies, maxima = load_homes(hue_dir, minutes)
    groups = service_membership()
    sensitivity = json.loads(MILL_SENSITIVITY.read_text())['minute_amplitude_sensitivity']
    mill_upper = max(float(year['1.5']['one_minute_peak_kw']) for year in sensitivity.values())
    sites = {'mill': facilities['mill'], 'public_ev': facilities['public_ev'],
             'gas_station': facilities['grasshoppers']}
    result = []
    for tx, members in sorted(groups.items()):
        ids = [r['customer_id'] for r in members]
        classes = {CLASS_BY_SITE.get(customer, 'residential') for customer in ids}
        if len(classes) != 1:
            raise ValueError(f'{tx}: mixed site classes')
        service = classes.pop()
        feeder, = {r['feeder_id'] for r in members}
        phase_multiplier = 1.0
        pf = POWER_FACTOR
        chargers = pv = storage = 0.
        individual_maxima = None
        home_donors = ''
        if service == 'residential':
            if any(placement.loc[r['customer_id'], 'meter_id'] != r['meter_id'] for r in members):
                raise ValueError(f'{tx}: placement and service meters differ')
            # Extending an hourly mean across its 60 minutes gives the same maximum
            # at minute and quarter-hour resolution, with the first occurrence at :00.
            profile = sum(proxies[home] for home in ids)
            single, time1 = peak(profile, start, 60)
            quarter, time15 = single, time1
            individual_maxima = sum(maxima[home] for home in ids)
            chargers, pv, storage = equipment.loc[ids].sum()
            home_donors = '|'.join(str(placement.loc[home, 'source_hue_home']) for home in ids)
            design_kw = HOME_UPLIFT * individual_maxima + chargers
            basis = '1.25 x sum of individual donor maxima + simultaneous private chargers'
            kva_options = HOME_KVA
            ll, ln, phases, wires, units = 240, 120, 1, 3, 1
        else:
            if len(members) != 1:
                raise ValueError(f'{tx}: the site requires a dedicated service')
            profile = sites[service]
            single, time1 = peak(profile, start, 1)
            quarter, time15 = peak(profile.reshape(-1, 15).mean(axis=1), start, 15)
            phases, wires = 3, 4
            if service == 'mill':
                design_kw = max(single, mill_upper)
                ll, ln, units = 600, 347, 1
                kva_options = MILL_PAD_KVA
                basis = 'Max of released minute scenario and mill generator 1.5x minute-amplitude sensitivity'
            else:
                ll, ln, units = 208, 120, 3
                kva_options = COMMERCIAL_BANK_KVA
                if service == 'gas_station':
                    design_kw = single * GAS_UPLIFT
                    basis = '1.25 x Grasshoppers main-meter proxy peak'
                else:
                    design_kw = EV_PORT_KW * len(EV_PAIRS)
                    pf = EV_POWER_FACTOR
                    # AB=2, BC=1, CA=1 equal phasor-current loads across line pairs.
                    # At A/B, the two contributions (2I and I) are 60 degrees apart,
                    # giving sqrt(7) I. Balanced per-line current would be 4I/sqrt(3).
                    phase_multiplier = math.sqrt(21) / 4
                    basis = '4 x 6.6 kW simultaneous ports; limiting line for AB/BC/CA/AB'
        reverse_kw = pv + storage * STORAGE_SENSITIVITY_PER_HOUR
        import_kva = design_kw * (1 + LOSS_ALLOWANCE) / pf
        limiting_line_kva = import_kva * phase_multiplier
        # At zero local demand assume 1:1 PV DC-to-AC and a 1C storage sensitivity.
        # Inverter discharge ratings are unknown. Apply the same thermal allowance
        # to this unity-PF reverse screen without treating losses as exported energy.
        reverse_kva = reverse_kw * (1 + LOSS_ALLOWANCE)
        design_kva = max(limiting_line_kva, reverse_kva)
        required = design_kva / PLANNING_UTILIZATION
        selected = next((kva for kva in kva_options if kva >= required), None)
        if selected is None or design_kw + 1e-7 < single:
            raise ValueError(f'{tx}: design envelope or available ratings insufficient')
        result.append(dict(
            transformer_id=tx, feeder_id=feeder, service_class=service, customer_count=len(ids),
            customer_ids='|'.join(ids), meter_ids='|'.join(r['meter_id'] for r in members),
            source_hue_home_ids=home_donors,
            primary_circuit_nominal_kv_ll=design['feeder_nominal_kv_ll'][feeder],
            secondary_voltage_ll_v=ll, secondary_voltage_ln_v=ln, secondary_phases=phases,
            secondary_wires=wires, secondary_connection='split_phase_center_tapped' if phases == 1 else 'grounded_wye',
            nameplate_kva=selected, unit_count=units, unit_kva=selected / units,
            load_resolution_minutes=60 if service == 'residential' else 1,
            peak_1min_kw=single, peak_1min_utc=time1, peak_15min_kw=quarter, peak_15min_utc=time15,
            design_basis=basis, sum_individual_home_maxima_kw=individual_maxima,
            home_charger_reserve_kw=chargers, pv_kw_dc=pv, battery_usable_kwh=storage,
            design_kw=design_kw, import_power_factor=pf, loss_allowance_fraction=LOSS_ALLOWANCE,
            import_apparent_kva=import_kva, ev_port_phase_pairs='|'.join(EV_PAIRS) if service == 'public_ev' else '',
            max_line_loading_multiplier=phase_multiplier, limiting_line_equivalent_kva=limiting_line_kva,
            battery_screen_kw_per_usable_kwh=STORAGE_SENSITIVITY_PER_HOUR if service == 'residential' else None,
            reverse_screen_power_factor=1.0 if service == 'residential' else None,
            reverse_screen_kw=reverse_kw, reverse_screen_kva=reverse_kva,
            limiting_direction='import' if limiting_line_kva >= reverse_kva else 'export',
            design_kva=design_kva, target_loading_fraction=PLANNING_UTILIZATION,
            required_nameplate_kva=required, design_loading_pct=100 * design_kva / selected,
        ))
    return result


def csv_text(rows):
    output = io.StringIO()
    writer = csv.DictWriter(output, rows[0].keys(), lineterminator='\n')
    writer.writeheader()
    for row in rows:
        writer.writerow({key: round(float(value), 6) if isinstance(value, (float, np.floating)) else value
                         for key, value in row.items()})
    return output.getvalue()


def read_rows(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def apply_ds21_resize(sizing):
    """Size replacements at the pre-change peak winding current, using the existing 80% target."""
    baseline = {r['transformer_id']: r for r in read_rows(AS_BUILT/'model'/OUTPUT.name)}
    service_checks = {r['asset_id']: r for r in read_rows(AS_BUILT/'release'/'asset-loading-checks.csv')
                      if r['asset_type'] == 'service_transformer'}
    if set(baseline) != set(service_checks) or set(baseline) != {r['transformer_id'] for r in sizing}:
        raise ValueError('Baseline sizing and chronological loading must cover the same service banks')
    parameters = read_rows(AS_BUILT/'model'/PARAMETERS.name)
    # The original parameter register contains the calibrated equipment types for each pole size.
    pole_types = {float(r['rated_kva']): dict(r) for r in parameters if r['asset_class'] == 'residential'}
    by_id = {r['transformer_id']:r for r in parameters}
    decisions = []
    for row in sizing:
        tx = row['transformer_id']
        check = service_checks[tx]
        old = row['nameplate_kva']
        if old != float(baseline[tx]['nameplate_kva']):
            raise ValueError(f'{tx}: baseline sizing no longer matches the pre-change DS21 study')
        if int(check['minutes_above_nameplate']) == 0:
            continue
        if row['service_class'] != 'residential' or row['unit_count'] != 1:
            raise ValueError(f'{tx}: replacement rule only applies to single residential pole units')
        peak_pct = float(check['peak_loading_pct'])
        equivalent = old * peak_pct / 100
        # On a 120/240 V centre-tapped can each half winding is rated S/(2 * 120 V).
        peak_current = 1000 * equivalent / row['secondary_voltage_ll_v']
        target = row['target_loading_fraction']
        required = max(equivalent, row['design_kva']) / target
        selected = next((kva for kva in HOME_KVA if kva >= required), None)
        if selected is None:
            raise ValueError(f'{tx}: no candidate covers {required:.2f} kVA')
        decisions.append(dict(transformer_id=tx, customer_ids=row['customer_ids'],
            baseline_kva=old, baseline_peak_winding_pct=peak_pct, baseline_peak_utc=check['timestamp_utc'],
            baseline_minutes_above_nameplate=int(check['minutes_above_nameplate']),
            baseline_peak_winding_a=peak_current, baseline_peak_winding_equivalent_kva=equivalent,
            original_design_kva=row['design_kva'], target_loading_fraction=target,
            required_nameplate_kva=required, replacement_kva=selected,
            predicted_peak_at_original_current_pct=100*equivalent/selected))
        row.update(nameplate_kva=selected, unit_kva=float(selected),
                   design_kva=required*target, required_nameplate_kva=required,
                   design_loading_pct=100*required*target/selected)
        row['design_basis'] += '; governing DS21 baseline peak secondary winding current (f2-transformer-resize.csv)'
        by_id[tx].update(pole_types[selected], transformer_id=tx)
    return parameters, decisions


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--hue-dir', type=Path, required=True)
    args.add_argument('--check', action='store_true')
    options = args.parse_args()
    sizing = calculate(options.hue_dir)
    parameters, decisions = apply_ds21_resize(sizing)
    for path, records in ((OUTPUT,sizing), (PARAMETERS,parameters), (RESIZE_RECORD,decisions)):
        output = csv_text(records)
        if options.check:
            if path.read_text(encoding='utf-8') != output:
                raise SystemExit(f'{path.name} differs from the recalculated design')
        else:
            path.write_text(output, encoding='utf-8')
    print(f'Checked 18 service banks, {len(decisions)} replacements and all 19 transformer parameter records.')


if __name__ == '__main__':
    main()
