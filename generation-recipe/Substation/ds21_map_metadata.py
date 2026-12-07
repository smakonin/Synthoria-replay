"""Join the checked DS21 chronology to the physical asset and billing-meter IDs."""
import csv
import hashlib
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
RELEASE = HERE.parent / 'final_dataset' / 'west-hydro'
ASSET_CHECKS = 'asset-loading-checks.csv'
METER_CHECKS = 'meter-voltage-checks.csv'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def attach_results(folder, collections):
    """Validate the source revision before attaching results to feeder and station features."""
    summary = json.loads((folder/'simulation-summary.json').read_text())
    for name in ('service-transformer-ratings.csv', 'transformer-electrical-parameters.csv',
                 'transformer-flow-summary.json'):
        if digest(HERE/name) != summary['network_model']['sha256'][name]:
            raise ValueError(f'{name} differs from the DS21 release. Rerun DS21 or use --static-only.')
    for name in (ASSET_CHECKS, METER_CHECKS):
        if digest(folder/name) != summary['files'][name]['sha256']:
            raise ValueError(f'DS21 file hash differs for {name}')
    control = summary['network_model']['control']
    static_control = json.loads((HERE/'transformer-flow-summary.json').read_text())['voltage_control']
    for k in ('setpoint_v_on_120_base','half_band_v','step_pct','minimum_tap','maximum_tap'):
        if control[k] != static_control[k]:
            raise ValueError(f'DS21 station controller differs from static study for {k}')
    assets, meters = {}, {}
    for collection in collections:
        for feature in collection['features']:
            p = feature['properties']
            assets[p['id']] = p
            if p['layer'] == 'service_point':
                meters[p['meter_id']] = p

    with (folder/ASSET_CHECKS).open(newline='') as f:
        loading = list(csv.DictReader(f))
    with (folder/METER_CHECKS).open(newline='') as f:
        voltages = [r for r in csv.DictReader(f) if r['period'] == '2015-2017']
    if (len(loading) != 262 or len({r['asset_id'] for r in loading}) != 262
            or len(voltages) != 59 or {r['meter_id'] for r in voltages} != set(meters)):
        raise ValueError('Incomplete DS21 asset or meter coverage')
    for r in loading:
        assets[r['asset_id']]['ds21_loading'] = {
            'peak_utc': r['timestamp_utc'], 'peak_loading_pct': float(r['peak_loading_pct']),
            'minutes_above_80pct': int(r['minutes_above_80pct']),
            'minutes_above_nameplate': int(r['minutes_above_nameplate']),
        }
    with (HERE/'f2-transformer-resize.csv').open(newline='') as f:
        for r in csv.DictReader(f):
            p = assets[r['transformer_id']]
            if (p['nameplate_kva'] != float(r['replacement_kva'])
                    or set(p['customer_ids']) != set(r['customer_ids'].split('|'))):
                raise ValueError(f"{p['id']} differs from the replacement decision")
            p['ds21_replacement'] = {
                'previous_kva': float(r['baseline_kva']),
                'previous_peak_winding_pct': float(r['baseline_peak_winding_pct']),
                'previous_minutes_above_nameplate': int(r['baseline_minutes_above_nameplate']),
                'design_target_fraction': float(r['target_loading_fraction']),
                'replacement_kva': float(r['replacement_kva']),
            }
    for r in voltages:
        p = meters[r['meter_id']]
        if r['transformer_id'] != p['transformer_id'] or r['customer_id'] != p['customer_id']:
            raise ValueError(f"{r['meter_id']} changed customer or transformer")
        p['ds21_voltage'] = {k: float(r[k]) for k in ('ln_min_v','ln_max_v','ll_min_v','ll_max_v')}
        p['ds21_voltage']['outside_normal_minutes'] = int(r['outside_normal_minutes'])
    record = {
        'local_years': [2015,2016,2017], 'local_utc_offset': '-08:00', 'interval_seconds': 60,
        'station_control': control,
        'project_relative_directory': 'final_dataset/west-hydro',
        'replacement_schedule_project_path': 'final_dataset/f2-transformer-resize.csv',
        'asset_checks': ASSET_CHECKS, 'meter_checks': METER_CHECKS,
        'sha256': {n: summary['files'][n]['sha256'] for n in (ASSET_CHECKS,METER_CHECKS)}
    }
    for collection in collections:
        collection['ds21_network_study'] = record
    return record
