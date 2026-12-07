"""Compare published DS21 network simulations with the same loads and different LTC settings.

Run with no arguments to compare the 123 V archive to the current release.
Use --previous-release to compare the 122.50 V archive to the same release.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import h5py
import numpy as np

from compare_f2_resize import FIELDS, HERE, LIMITS, N, START, audit_release, read_rows, require, sample

BASELINE = HERE / 'Archive/DS21-before-tap-adjustment'
PREVIOUS = HERE / 'Archive/DS21-122.50V'
RELEASE = HERE.parent / 'final_dataset/west-hydro'
INVARIANT_FILES = ('service-transformer-ratings.csv', 'transformer-electrical-parameters.csv',
                   'feeder-conductors.csv', 'West Hydro transformer sizing.json')


def class_extrema(result):
    """Retain both extrema and worst margins in volts within each common service class."""
    groups = {}
    for meter, assignment in result['services'].items():
        key = assignment['service_class']
        band = LIMITS[int(assignment['secondary_voltage_ll_v'])]
        group = groups.setdefault(key, {'meters': 0, 'extrema': {}})
        group['meters'] += 1
        for field, limit in zip(FIELDS, band):
            value = result['extrema'][meter][field]
            margin = value-limit if 'min' in field else limit-value
            prev = group['extrema'].get(field)
            if prev is None or margin < prev['margin_v']:
                group['extrema'][field] = dict(meter_id=meter, value_v=value, limit_v=limit,
                    margin_v=margin, timestamp_utc=result['extrema_utc'][meter][field])
    return groups


def event_voltages(folder, summary, events, result):
    by_id = {r['site']: (b,r['channels']) for b,r in summary['nilmtk']['building_map'].items()}
    values = {}
    with h5py.File(folder/'west-hydro.h5') as f:
        for ts, meter in sorted(events):
            sec = int(datetime.fromisoformat(ts.replace('Z','+00:00')).timestamp())
            minute = (sec-START)//60
            b, channels = by_id[meter]
            volts = {}
            for k, meta in channels.items():
                step = f[f'building{b}/elec/meter{k}/table'][minute]
                require(step['index'] == sec * 1_000_000_000, f'{ts} {meter}: time mismatch')
                volts[meta['name']] = float(step['values_block_0'][0])
            band = LIMITS[int(result['services'][meter]['secondary_voltage_ll_v'])]
            outside = [name for i,name in enumerate(FIELDS) if
                       (volts[name] < band[i] if i % 2 == 0 else volts[name] > band[i])]
            require(bool(outside) == ((ts,meter) in result['exceptions']), f'{ts} {meter}: voltage flags')
            values[ts,meter] = dict(voltages_v=volts, out_of_range_fields=outside,
                                     tap_position=int(result['taps'][minute]))
    return values


def verify_controller(folder, summary, history):
    control = summary['network_model']['control']
    t = control['setpoint_v_on_120_base']
    b = control['half_band_v']
    axis = (START+np.arange(N,dtype=np.int64)*60)*1_000_000_000
    with h5py.File(folder/'west-hydro.h5') as f:
        info = summary['nilmtk']['building_map']['1']
        by_name = {m['name']: k for k,m in info['channels'].items()}
        bus = sample(f[f"building1/elec/meter{by_name['bus_120v_base']}/table"],axis)
        commands = sample(f[f"building1/elec/meter{by_name['tap_next_change']}/table"],axis)
    expected = np.where((bus<t-b) & (history<control['maximum_tap']),1,
                        np.where((bus>t+b) & (history>control['minimum_tap']),-1,0))
    require(history[0] == control['initial_tap'], 'Initial tap differs')
    require(np.array_equal(expected, commands) and np.array_equal(np.diff(history), commands[:-1]),
            'Applied tap history does not follow the delayed controller')
    changed = np.flatnonzero(np.diff(history)) + 1
    ledger = read_rows(folder/'tap-events.csv')
    require(len(ledger) == len(changed), 'Incorrect tap ledger length')
    local_zone = timezone(timedelta(hours=-8))
    for i, row in zip(changed, ledger):
        timestamp = datetime.fromtimestamp(START + int(i)*60, timezone.utc)
        require(row['timestamp_utc'] == timestamp.strftime('%Y-%m-%dT%H:%M:%SZ') and
                row['datetime_local'] == timestamp.astimezone(local_zone).isoformat(sep=' '),
                f"Tap ledger time differs at minute {i}")
        require((int(row['previous_tap']), int(row['new_tap']), int(row['step_direction'])) ==
                (history[i-1], history[i], commands[i-1]) and
                (float(row['previous_bus_120base_v']), float(row['new_bus_120base_v'])) ==
                (bus[i-1], bus[i]), f"Tap ledger values differ at minute {i}")
    return dict(up=int((np.diff(history)>0).sum()), down=int((np.diff(history)<0).sum()),
                first=int(history[0]), last=int(history[-1]), minimum=int(history.min()), maximum=int(history.max()))


def compare(before_folder, after_folder, before_ratings, after_ratings):
    old_summary = json.loads((before_folder/'simulation-summary.json').read_text())
    new_summary = json.loads((after_folder/'simulation-summary.json').read_text())
    old = audit_release(before_folder,before_ratings)
    new = audit_release(after_folder,after_ratings)
    require(old['load_sha256']==new['load_sha256'] and old['ratings']==new['ratings'],
            'Customer inputs or service-bank ratings differ')
    require(old_summary['nilmtk']['building_map']==new_summary['nilmtk']['building_map'],
            'Network channel or customer map differs')
    require(old['assets'].keys()==new['assets'].keys(), 'Compared physical asset sets differ')
    for a,b in zip(old['customer'],new['customer']):
        require(np.array_equal(a,b), 'Customer power differs at feeder boundary')
    for path in INVARIANT_FILES:
        require(old_summary['network_model']['sha256'][path]==new_summary['network_model']['sha256'][path],
                f'{path}: network configuration changed')
    controls = [s['network_model']['control'] for s in (old_summary,new_summary)]
    require(controls[0].keys() == controls[1].keys(), 'Controller fields differ')
    changes = {key: [controls[0][key],controls[1][key]] for key in controls[0]
               if controls[0][key] != controls[1][key]}
    require(bool(changes) and changes.keys() <= {'setpoint_v_on_120_base', 'half_band_v'},
            f'Unexpected control change: {changes}')
    prior_events = old['exceptions']
    old_volts = event_voltages(before_folder,old_summary,prior_events,old)
    new_volts = event_voltages(after_folder,new_summary,prior_events,new)
    events = []
    for ts, meter in sorted(prior_events):
        v = int(old['services'][meter]['secondary_voltage_ll_v'])
        events.append(dict(timestamp_utc=ts, meter_id=meter, limits_v=dict(zip(FIELDS,LIMITS[v])),
                           before=old_volts[ts,meter], after=new_volts[ts,meter]))
    for r, folder, summary in ((old,before_folder,old_summary),(new,after_folder,new_summary)):
        r['period']['tap_positions'] = verify_controller(folder,summary,r['taps'])
        r['period']['voltage_by_service_class'] = class_extrema(r)
        r['period']['h01_extrema_utc'] = r['extrema_utc']['SYN-M01']
        r['period']['operating_rule'] = summary['network_model']['control']
    old_ops, new_ops = (r['period']['tap_operations'] for r in (old, new))
    delta = dict(tap_operations=new_ops-old_ops,
                 tap_operations_pct=(100*(new_ops-old_ops)/old_ops if old_ops else None),
                 network_loss_kwh=1000*(new['period']['network_loss_mwh']-old['period']['network_loss_mwh']),
                 out_of_range_meter_minutes=len(new['exceptions'])-len(prior_events))
    return dict(comparison='Same signed customer loads and resized equipment, fixed UTC−08:00, 2015–2017.',
                verification='Scanned each run’s 59 service meters across four voltage quantities for each of '
                             '1,578,240 UTC interval starts. Checked inclusive service bounds, extrema, events, '
                             'feeder demand, station energy balance, all next-minute tap commands and '
                             'the timing, direction and bus voltages of each recorded tap change.',
                minutes_per_meter=N, meter_minutes_checked_per_run=N*59,
                baseline_summary_sha256=old['summary_sha256'], adjusted_summary_sha256=new['summary_sha256'],
                input_sha256=old['load_sha256'], controller_changes=changes,
                equipment_model_sha256={k: old_summary['network_model']['sha256'][k] for k in INVARIANT_FILES},
                before=old['period'], after=new['period'], change_from_baseline=delta,
                baseline_exception_rechecks=events,
                baseline_meter_minutes_restored=len(prior_events-new['exceptions']),
                new_outside_normal_meter_minutes=sorted(new['exceptions']-prior_events))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--previous-release', action='store_true', help='Use the 122.50 V baseline and comparison file')
    p.add_argument('--before',type=Path)
    p.add_argument('--after',type=Path,default=RELEASE)
    p.add_argument('--before-ratings',type=Path)
    p.add_argument('--after-ratings',type=Path,default=HERE/'service-transformer-ratings.csv')
    p.add_argument('--output',type=Path)
    args = p.parse_args()
    reference = PREVIOUS if args.previous_release else BASELINE
    default_output = ('DS21-122.50V-to-122.25V-comparison.json' if args.previous_release
                      else 'DS21-tap-setting-comparison.json')
    report = compare(args.before or reference/'release', args.after,
                     args.before_ratings or reference/'model/service-transformer-ratings.csv', args.after_ratings)
    (args.output or HERE/default_output).write_text(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False)+'\n')
    print(f"{report['baseline_meter_minutes_restored']} prior meter-minutes restored; "
          f"{report['after']['out_of_range_meter_minutes']} remaining meter-minutes out of range")
