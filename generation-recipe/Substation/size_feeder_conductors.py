"""Rebuild the West Hydro feeder conductor study, from the outgoing takeoffs to 59 meters.

python3 Substation/size_feeder_conductors.py --hue-dir /path/to/HUE [--check]
Requires NumPy, pandas and openpyxl. Reuses the station HUE proxy and local transformer cases.
"""
import argparse
import csv
import io
import hashlib
import json
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

from conductor_geometry import electrical_length_m, wall_to_meter_m
from feeder_power_flow import Network, PHASES
from size_service_transformers import HOME_UPLIFT, ZONE, load_homes
from size_station_transformer import FACILITIES, HERE, ROOT, PLACEMENT, WORKBOOK, sha256

LOADING_TARGET = .80
VOLTAGE_BUDGET = 3.0
LAYERS = ('primary_span', 'primary_cable', 'secondary_span', 'service_drop')
NORMAL_RANGE = {240: (110, 125, 220, 250), 208: (112, 125, 194, 216), 600: (318, 360, 550, 625)}


def table(path):
    with path.open(newline='', encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def read_network():
    services, segments, voltages, terminals = [], [], {}, {}
    for feeder in ('F1', 'F2'):
        collection = json.loads((HERE / f'{feeder} distribution network.geojson').read_text())
        voltages[feeder] = collection['primary_nominal_kv_ll'] * 1000
        services.extend(table(HERE / f'{feeder} service connections.csv'))
        for f in collection['features']:
            p = f['properties']
            if p['layer'] in LAYERS:
                segments.append(p)
            if p['layer'] == 'service_point':
                terminals[p['id']] = p
    if len({r['meter_id'] for r in services}) != 59 or len(services) != 59:
        raise ValueError('Expected one service per registered meter')
    return services, segments, voltages, terminals


def case_inputs(services, hue_dir):
    ratings = {r['transformer_id']: r for r in table(HERE/'service-transformer-ratings.csv')}
    station = json.loads((HERE/'West Hydro transformer sizing.json').read_text())
    for donor in station['residential_proxy']['donors'].values():
        if sha256(hue_dir/donor['source_file']) != donor['sha256']:
            raise ValueError(f"{donor['source_file']}: HUE input differs from the station study")
    for source in station['facility_sources'].values():
        if sha256(ROOT/source['file']) != source['sha256']:
            raise ValueError(f"{source['file']}: facility input differs from the dated station record")
    peaks = station['coincident_peaks_kw']['one_minute_mixed_resolution']
    snapshots = {'station_peak': peaks['station_kw'], 'f2_peak': peaks['F2_kw']}
    data = {k: [] for k in ('import', 'export', *snapshots)}
    ports = {'import': np.full(4, 6.6), 'export': np.zeros(4)}
    hours = pd.date_range('2015-01-01', '2018-01-01', tz=ZONE, inclusive='left', freq='h').tz_convert('UTC')
    # Only the hourly positions are used by load_homes; give it the canonical minute grid.
    minutes = pd.date_range(hours[0], periods=60*len(hours), freq='min')
    _, equipment, proxies, maxima = load_homes(hue_dir, minutes)
    ev_file = ROOT/FACILITIES['public_ev'][0]
    ev_cols = ['port_1_kw', 'port_2_kw', 'port_3_kw', 'port_4_kw']
    stamps = {pd.Timestamp(record['utc']): key for key, record in snapshots.items()}
    for chunk in pd.read_csv(ev_file, usecols=['utc', *ev_cols], chunksize=150000):
        t = pd.to_datetime(chunk.utc, utc=True)
        for when, key in stamps.items():
            rows = chunk.loc[t==when, ev_cols]
            if len(rows):
                if key in ports or len(rows) != 1:
                    raise ValueError(f'Duplicate EV timestamp {when}')
                ports[key] = rows.iloc[0].to_numpy(float)
    pf = []
    for service in services:
        home = service['customer_id']
        rating = ratings[service['transformer_id']]
        typ = rating['service_class']
        pf.append(float(rating['import_power_factor']))
        if typ == 'residential':
            charger, pv, storage = equipment.loc[home]
            data['import'].append(float(HOME_UPLIFT*maxima[home]+charger))
            data['export'].append(-float(pv+storage))
            for name, rec in snapshots.items():
                index = hours.get_loc(pd.Timestamp(rec['utc']).floor('h'))
                data[name].append(float(proxies[home][index]))
        else:
            data['import'].append(float(rating['design_kw']))
            data['export'].append(0.)
            column = {'mill':'mill_kw','gas_station':'grasshoppers_kw','public_ev':'public_ev_kw'}[typ]
            for name, rec in snapshots.items():
                data[name].append(float(rec[column]))
    active = {k: np.array(v) for k,v in data.items()}
    for tx, r in ratings.items():
        members = [s['transformer_id'] == tx for s in services]
        if abs(active['import'][members].sum()-float(r['design_kw']))>2e-5 or abs(
                -active['export'][members].sum()-float(r['reverse_screen_kw']))>2e-5:
            raise ValueError(f'{tx}: allocated per-meter design powers differ from the transformer study')
    for name, rec in snapshots.items():
        if abs(active[name].sum()-rec['station_kw'])>5e-5:
            raise ValueError(f'{name}: meter powers differ from station study')
    return ratings, active, ports, np.array(pf), snapshots


def primary_assignment(ratings):
    # Largest single-phase bank first; ties resolve on transformer ID and phase index.
    phases = {}
    totals = np.zeros(3)
    homes = (r for r in ratings.values() if r['service_class']=='residential')
    for r in sorted(homes, key=lambda row: (-float(row['design_kw']),row['transformer_id'])):
        chosen = int(np.argmin(totals))
        phases[r['transformer_id']] = chosen
        totals[chosen] += float(r['design_kw'])
    return phases


def phase_labels(network, segments, services, phases):
    result, pending = {}, []
    for i, e in enumerate(segments):
        if network.primary[i]:
            labels = set()
            if e.get('circuit_phases')==3 or e['branch_id'] in ('F1','F2'):
                labels.update('ABC')
            for s, used in zip(services, network.incidence[i]):
                if used:
                    labels.update(PHASES[phases[s['transformer_id']]] if s['transformer_id'] in phases else 'ABC')
            if not labels:
                pending.append(e)
                continue
            result[e['id']] = ''.join(sorted(labels))
        else:
            result[e['id']] = 'L1L2' if e['secondary_phases']==1 else 'ABC'
    to_id = {e['to_node_id']:e['id'] for e in segments}
    while pending:
        unassigned = []
        for e in pending:
            upstream = to_id.get(e['from_node_id'])
            if upstream in result:
                result[e['id']] = result[upstream]
            else:
                unassigned.append(e)
        if len(unassigned)==len(pending):
            raise ValueError('Unenergized primary terminal extension')
        pending = unassigned
    return result


def conductor_options(segments):
    catalogue = table(HERE/'conductor-catalogue.csv')
    options = []
    for segment in segments:
        ug = segment.get('installation') == 'underground'
        category = ('ug' if ug else 'oh') + ('_primary' if segment['layer'].startswith('primary') else '_secondary')
        candidates = sorted((c for c in catalogue if c['category']==category), key=lambda c:float(c['ampacity_per_set_a']))
        if not ug and segment['branch_id'] in ('F1','F2') and segment['layer']=='primary_span':
            candidates=[c for c in candidates if c['conductor_code']=='OH-ACSR-266.8']
        options.append([])
        # Exhaust single runs first. Parallel UG sets must increase aggregate ampacity
        # and reduce effective resistance compared with the last available option.
        last_amp, last_r = 0., float('inf')
        max_sets = 4 if category=='ug_secondary' else 1
        if segment['layer']=='secondary_span' and segment.get('primary_span_id'):
            max_sets = 2
        if segment['layer']=='service_drop' and category=='oh_secondary':
            candidates=[c for c in candidates if not c['conductor_code'].startswith('OH-NS75-')]
        for sets in range(1, max_sets+1):
            for c in candidates:
                amp = float(c['ampacity_per_set_a'])*sets
                r = float(c['phase_r_ohm_km'])/sets
                if amp>last_amp and r<last_r:
                    options[-1].append((c,sets))
                    last_amp, last_r = amp, r
        if not options[-1]:
            raise ValueError(f"No conductor for {segment['id']}")
    return options


def parameters(selected, options, lengths):
    z = np.empty((len(selected),4), dtype=complex)
    amp = np.empty((len(selected),4))
    for i, col in enumerate(selected):
        c, n = options[i][col]
        phase = complex(float(c['phase_r_ohm_km']),float(c['phase_x_ohm_km']))
        neutral = complex(float(c['neutral_r_ohm_km']),float(c['neutral_x_ohm_km']))
        z[i] = np.array([phase, phase, phase, neutral])*lengths[i]/(1000*n)
        amp[i] = [n*float(c['ampacity_per_set_a'])]*3+[n*float(c['neutral_ampacity_per_set_a'])]
    return z, amp


def select_sizes(net, segments, options, lengths, active, pf, ports):
    size = np.zeros(len(segments),dtype=int)
    reason = [set(['route_minimum']) for _ in segments]
    largest = np.array([len(o)-1 for o in options])
    for step in range(100):
        z, amp = parameters(size, options, lengths)
        runs = {k: net.flow(z, kw, pf, ports[k]) for k, kw in active.items()}
        current = np.maximum.reduce([f['currents'] for f in runs.values()])
        overloaded = np.nonzero((current/amp).max(axis=1)>LOADING_TARGET)[0]
        if len(overloaded):
            for e in overloaded:
                if size[e]==largest[e]:
                    raise ValueError(f"{segments[e]['id']}: catalogue exhausted for ampacity")
                size[e]+=1
                reason[e].add('thermal')
            continue
        # For each failing meter, upgrade one contributing segment: largest estimated
        # decrease in per-unit voltage drop based on its actual phase and neutral current.
        upgrades = set()
        following_z,_ = parameters(np.minimum(size+1,largest),options,lengths)
        for case, flow in runs.items():
            outside = (flow['drop']>VOLTAGE_BUDGET)|(flow['rise']>VOLTAGE_BUDGET)
            for meter in np.flatnonzero(outside):
                path = np.flatnonzero(net.incidence[:,meter] & (size<largest))
                if not len(path):
                    raise ValueError(f"Voltage budget cannot be met at {net.services[meter]['meter_id']}")
                base_v = np.where(net.primary[path],net.primary_ll[meter]/np.sqrt(3),net.nominal_ln[meter])
                improvement = abs(z[path]-following_z[path])*flow['currents'][path]
                scores = (improvement[:,:3].max(axis=1)+improvement[:,3])/base_v
                upgrades.add(path[np.argmax(scores)])
        if not upgrades:
            # An upgrade shared by several meters can make a preceding individual
            # upgrade redundant. Retest each smaller construction in the final network.
            # Deterministic order: longest upgraded segment first, then segment ID.
            ordered = sorted(np.flatnonzero(size), key=lambda e: (-lengths[e], segments[e]['id']))
            for e in ordered:
                while size[e]:
                    trial_size = size.copy()
                    trial_size[e] -= 1
                    trial_z, trial_amp = parameters(trial_size,options,lengths)
                    trial = {case:net.flow(trial_z,kw,pf,ports[case]) for case,kw in active.items()}
                    if any(np.max(v['currents']/trial_amp)>LOADING_TARGET or
                           max(np.max(v['drop']),np.max(v['rise']))>VOLTAGE_BUDGET for v in trial.values()):
                        break
                    size,z,amp,runs = trial_size,trial_z,trial_amp,trial
                if size[e]==0:
                    reason[e]={'route_minimum'}
            return size,z,amp,runs,reason
        for e in upgrades:
            size[e]+=1
            reason[e].add('voltage')
    raise ValueError('Conductor selections did not converge')


def rounded(row):
    return {k: round(float(v), 6) if isinstance(v,(float,np.floating)) else v for k,v in row.items()}


def run(hue_dir):
    services, segments, volts, terminals = read_network()
    ratings, active, ports, pf, snapshots = case_inputs(services,hue_dir)
    phases = primary_assignment(ratings)
    net = Network(services, segments, phases, volts)
    labels = phase_labels(net,segments,services,phases)
    lengths = np.array([electrical_length_m(e, terminals.get(e['to_node_id'])) for e in segments])
    options = conductor_options(segments)
    size,z,amp,flows,reasons = select_sizes(net,segments,options,lengths,active,pf,ports)
    current = np.maximum.reduce([f['currents'] for f in flows.values()])
    loading = 100*np.max(current/amp,axis=1)
    edges, meters = [], []
    for i,e in enumerate(segments):
        c, n = options[i][size[i]]
        row = dict(segment_id=e['id'], feeder_id=e['feeder_id'], layer=e['layer'],
                   from_node_id=e['from_node_id'],to_node_id=e['to_node_id'],
                   downstream_meter_ids='|'.join(sorted(r['meter_id'] for r,used in zip(services,net.incidence[i]) if used)),
                   phase_set=labels[e['id']], conductor_code=c['conductor_code'], gauge=c['gauge'],material=c['material'],
                   parallel_sets=n, route_length_m=e['length_m'], electrical_length_m=lengths[i],
                   wall_to_meter_m=wall_to_meter_m(e, terminals.get(e['to_node_id'])))
        for field in ('phase_r_ohm_km','phase_x_ohm_km','neutral_r_ohm_km','neutral_x_ohm_km',
                      'ampacity_per_set_a','neutral_ampacity_per_set_a','neutral_gauge','neutral_material'):
            row[field]=c[field]
        row.update(peak_current_a=current[i].max(), peak_neutral_a=current[i,3],peak_loading_pct=loading[i],
                   sizing_basis='|'.join(sorted(reasons[i])))
        for name,f in flows.items():
            row[name+'_loss_kw'] = f['loss'][i]
        edges.append(rounded(row))
    for i,r in enumerate(services):
        service = ratings[r['transformer_id']]['service_class']
        row = dict(meter_id=r['meter_id'],customer_id=r['customer_id'],feeder_id=r['feeder_id'],
                   transformer_id=r['transformer_id'],service_class=service,
                   primary_phase_set=PHASES[phases[r['transformer_id']]] if r['transformer_id'] in phases else 'ABC',
                   path_segment_ids='|'.join(net.paths[i]), nominal_ll_v=int(r['secondary_voltage_ll_v']),
                   nominal_ln_v=int(r['secondary_voltage_ln_v']),voltage_base_ln_v=net.nominal_ln[i],
                   primary_length_m=lengths[net.incidence[:,i]&net.primary].sum(),
                   secondary_length_m=lengths[net.incidence[:,i]&~net.primary].sum())
        low_ln,hi_ln,low_ll,hi_ll=NORMAL_RANGE[row['nominal_ll_v']]
        for name,f in flows.items():
            row[name+'_kw'] = -active[name][i] if name=='export' else active[name][i]
            for label in ('ll_min','ll_max','ln_min','ln_max'):
                row[f'{name}_meter_{label}_v']=f[label][i]
            row[name+'_drop_pct']=f['drop'][i]
            row[name+'_rise_pct']=f['rise'][i]
            row[name+'_allocated_loss_kw']=f['allocated'][i]
            row[name+'_within_normal_range'] = (f['ln_min'][i]>=low_ln and f['ln_max'][i]<=hi_ln and
                                                f['ll_min'][i]>=low_ll and f['ll_max'][i]<=hi_ll)
            if not row[name+'_within_normal_range']:
                raise ValueError(f"{r['meter_id']}: outside normal service range in {name}")
        meters.append(rounded(row))
    summary = {'boundary':'Outgoing F1/F2 takeoffs at nominal voltage to utility meters. Ideal service transformers. Only conductor series impedance and I²R losses.',
               'source_timestamps_utc':{k:v['utc'] for k,v in snapshots.items()},
               'limits': {'worst_conductor_drop_or_rise_pct':VOLTAGE_BUDGET,'max_fraction_of_screening_ampacity':LOADING_TARGET},
               'phase_assignment':{tx:PHASES[phase] for tx,phase in sorted(phases.items())},
               'conductor_segment_count':len(segments),'meter_count':len(services),
               'unloaded_segment_count':sum(not e['downstream_meter_ids'] for e in edges),
               'conductor_code_counts':dict(sorted(Counter(e['conductor_code'] for e in edges).items())),
               'cases':{}}
    for name, f in flows.items():
        stats={}
        for feeder in ('F1','F2'):
            serv=[i for i,s in enumerate(services) if s['feeder_id']==feeder]
            edge=[i for i,e in enumerate(segments) if e['feeder_id']==feeder]
            i=max(serv,key=lambda j:f['drop'][j])
            j=max(serv,key=lambda j:f['rise'][j])
            stats[feeder]=rounded(dict(net_customer_kw=active[name][serv].sum(),
                customer_allocated_loss_kw=f['allocated'][serv].sum(),conductor_loss_kw=f['loss'][edge].sum(),
                primary_loss_kw=sum(f['loss'][k] for k in edge if net.primary[k]),
                secondary_loss_kw=sum(f['loss'][k] for k in edge if not net.primary[k]),
                max_drop_pct=f['drop'][i],max_drop_meter=services[i]['meter_id'],
                max_rise_pct=f['rise'][j],max_rise_meter=services[j]['meter_id'],
                max_loading_pct=100*np.max(f['currents'][edge]/amp[edge])))
        summary['cases'][name]=stats
    summary['model_version']='WestHydro-ConductorStudy-v1'
    summary['case_definitions']={
        'import':'Each home at 1.25 times its own HUE donor maximum plus assigned EV charging; mill 1.5x fluctuation sensitivity; Grasshoppers meter maximum times 1.25; all four public ports at 6.6 kW. Positive residential demand divided 60/40 between 120 V legs with heavy legs aligned. No upstream loss multiplier.',
        'export':'Zero native load and idle facilities; simultaneous 240 V residential PV and one-hour battery discharge at unity power factor.',
        'station_peak':'2015–2017 estimated station active-power peak. Facility minute meters, HUE hourly donor proxies for each home. Effective residential 60/40 split, measured-in-scenario public port powers.',
        'f2_peak':'2015–2017 estimated F2 active-power peak. Same household and individual port treatment as station_peak.'}
    summary['assumptions']={
        'network':'Per-wire series impedance, explicit metallic neutral; no parallel earth path, mutual coupling matrix, shunt charging, service transformer impedance, losses or internal mill wiring. Zero source impedance at each 24.94 kV takeoff; ideal zero-shift wye equivalents on three-phase sites, centre-tapped 1-phase household transformers. Constant P/Q loads.',
        'geometry':'Level terrain; straight overhead chord using endpoint attachment heights; service mast lead to the meter in series. Underground follows mapped route plus both vertical transitions to burial depth.',
        'allocation':'Each wire I²R is divided among its downstream meters in proportion to absolute phasor-current contributions on that wire. One sum of allocations per feeder equals its physical conductor losses.',
        'selection':'Smallest catalogue construction first, BC Hydro 266.8 kcmil ACSR floor on F1 and F2 trunk, 1/0 ACSR on branches. Check all four cases. Upgrade segments for current or path voltage, then retest possible reductions longest run first. Largest gauges 397.5 and 477 kcmil restricted to supporting LV spans, not house drops.',
        'parallel':'Equal-length, equal-gauge sets share current equally with net impedance divided by count. For overhead paired sets use common end terminations on the same supports; for underground sets model separate equivalent raceways. Soil thermal interaction, harmonic currents and mechanical support/clearance are not solved.',
        'transformer_phases':'Residential transformers assigned by descending group design import to the least-loaded F2 phase. Shared/trunk primaries carry the phase union of downstream connections; unloaded endpoints inherit incoming supply. Public EV port pairs AB/BC/CA/AB.',
        'voltage':'Drop uses the lowest per-unit terminal voltage, rise the highest, evaluating both line-neutral and line-line. Positive drop means undervoltage; negative rise means all terminals are below nominal. Nameplate 120/208 and 347/600 pairs are rounded; calculations use exact VLL/sqrt(3) for wye.',
        'normal_voltage_ranges_v':'BC Hydro-hosted CEATI Section 1.2.1: applicable L-N and L-L limits for 120/240, 120/208 and 347/600 V. The standalone service voltages are conductor-only and cannot establish complete service quality.'}
    topology_record=[{k:r[k] for k in ('segment_id','from_node_id','to_node_id','route_length_m',
                        'electrical_length_m','downstream_meter_ids','phase_set')} for r in edges]
    service_record=[{k:r[k] for k in ('meter_id','transformer_id','primary_phase_set','path_segment_ids',
                       'nominal_ln_v','nominal_ll_v')} for r in meters]
    def fingerprint(rows):
        return hashlib.sha256(json.dumps(rows,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    source_paths=[HERE/'conductor-catalogue.csv',HERE/'service-transformer-ratings.csv',
                  HERE/'West Hydro transformer sizing.json',ROOT/PLACEMENT,ROOT/WORKBOOK]
    summary['provenance']={'electrical_route_and_membership_sha256':fingerprint(topology_record),
        'meter_path_sha256':fingerprint(service_record),
        'source_file_sha256':{str(p.relative_to(ROOT)):sha256(p) for p in source_paths}}
    # For the only double overhead span(s), rerun the same load case and all
    # other final assignments using the largest available single triplex instead.
    summary['parallel_overhead_comparison']=[]
    for e, (asset,opts) in enumerate(zip(segments,options)):
        chosen, count=opts[size[e]]
        if asset['layer']!='secondary_span' or count==1:
            continue
        single=max(i for i,(_,n) in enumerate(opts) if n==1)
        trial_size=size.copy(); trial_size[e]=single
        trial_z,_=parameters(trial_size,options,lengths)
        before=net.flow(trial_z,active['import'],pf,ports['import'])
        customers=np.flatnonzero(net.incidence[e])
        summary['parallel_overhead_comparison'].append({
           'segment_id':asset['id'],'single_code':opts[single][0]['conductor_code'],
           'selected_code':chosen['conductor_code'],'sets':count,
           'meter_drop_pct_single_vs_selected':{services[i]['meter_id']:[round(float(before['drop'][i]),6),
                       round(float(flows['import']['drop'][i]),6)] for i in customers}})
    return edges,meters,summary


def csv_text(rows):
    txt=io.StringIO()
    writer=csv.DictWriter(txt,rows[0],lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return txt.getvalue()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hue-dir', type=Path, required=True)
    parser.add_argument('--check', action='store_true')
    args=parser.parse_args()
    edges,meters,summary=run(args.hue_dir)
    outputs={'feeder-conductors.csv':csv_text(edges),'meter-voltage-loss.csv':csv_text(meters),
             'feeder-conductor-summary.json':json.dumps(summary,indent=2,ensure_ascii=False)+'\n'}
    for name, txt in outputs.items():
        path=HERE/name
        if args.check:
            if txt!=path.read_text(encoding='utf-8'):
                raise ValueError(f'{name}: recomputation differs')
        else:
            path.write_text(txt,encoding='utf-8')
    print(f"{len(edges)} conductors and {len(meters)} meter paths verified across {len(summary['cases'])} operating cases.")


if __name__=='__main__':
    main()
