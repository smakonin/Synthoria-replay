"""Rebuild four steady-state 60 kV source-to-meter cases with frozen feeder conductors.

Run with the bundled NumPy, pandas and openpyxl Python and --hue-dir /path/to/HUE.
Use --check to verify the released records without writing them.
"""
import argparse
import json
from pathlib import Path

import numpy as np

from size_feeder_conductors import (
    HERE, NORMAL_RANGE, case_inputs, csv_text, primary_assignment, read_network, rounded, sha256, table,
)
from transformer_power_flow import TransformerNetwork, voltage_extremes

STATION = 'SUB01-T1'
STEP_PCT = 0.625
MAX_TAP = 16
SETPOINT = 122.25
HALF_BAND = 0.75
REFERENCE_LTC = (124., 1.5)
VFIELDS = ('ln_min_v', 'ln_max_v', 'll_min_v', 'll_max_v')
ALLOCATIONS = ('allocated_line_loss_kw', 'allocated_service_core_loss_kw', 'allocated_service_load_loss_kw',
               'allocated_station_core_loss_kw', 'allocated_station_load_loss_kw')


def check_bands(values, limits):
    lo_ln, hi_ln, lo_ll, hi_ll = limits.T
    ln_min, ln_max, ll_min, ll_max = values.T
    return (ln_min >= lo_ln) & (ln_max <= hi_ln) & (ll_min >= lo_ll) & (ll_max <= hi_ll)


def registered_lines(segments):
    lines = {r['segment_id']: r for r in table(HERE/'feeder-conductors.csv')}
    if set(lines) != {e['id'] for e in segments}:
        raise ValueError('Conductor schedule differs from mapped routes')
    z, amps = [], []
    for e in segments:
        row = lines[e['id']]
        n = int(row['parallel_sets'])
        length = float(row['electrical_length_m'])
        phase = complex(float(row['phase_r_ohm_km']),float(row['phase_x_ohm_km']))
        neutral = complex(float(row['neutral_r_ohm_km']),float(row['neutral_x_ohm_km']))
        z.append(np.array([phase,phase,phase,neutral]) * length/(1000*n))
        amps.append([n*float(row['ampacity_per_set_a'])]*3+[n*float(row['neutral_ampacity_per_set_a'])])
    return np.array(z), np.array(amps)


def solve_control(net, z, kw, pf, ports, limits, setpoint=SETPOINT, half_band=HALF_BAND):
    # Each of the four independent operating points starts at neutral. A common
    # ganged LTC moves one step at a time until the mean sensed LV voltage is in band.
    cache = {}
    def solve(tap):
        if tap not in cache:
            cache[tap] = net.solve(z,kw,pf,ports,tap*STEP_PCT)
        return cache[tap]
    def bus_voltage(flow):
        return float(flow['station_bus_pu'] * 120)
    def reachable(start):
        tap = start
        for _ in range(MAX_TAP*2+1):
            v = bus_voltage(solve(tap))
            if setpoint-half_band <= v <= setpoint+half_band:
                return tap
            updown = 1 if v < setpoint else -1
            tap += updown
            if abs(tap)>MAX_TAP:
                break
        raise ValueError('No attainable in-band tap')
    chosen = reachable(0)
    # Previous tap history can leave a regulator at any in-band position. Walk
    # beyond the chosen tap in each direction and report all such positions.
    allowed = [chosen]
    for direction in (-1,1):
        tap = chosen + direction
        while abs(tap)<=MAX_TAP and setpoint-half_band <= bus_voltage(solve(tap)) <= setpoint+half_band:
            allowed.append(tap)
            tap += direction
    sensitivity = []
    for tap in sorted(allowed):
        f = solve(tap)
        violations = np.flatnonzero(~check_bands(f['values'],limits))
        sensitivity.append(rounded(dict(tap_position=tap,boost_pct=tap*STEP_PCT,
            bus_v_on_120_base=bus_voltage(f),
            outside_normal=[net.services[i]['meter_id'] for i in violations],
            syn_m56_max_ln_v=f['values'][next(i for i,s in enumerate(net.services) if s['meter_id']=='SYN-M56'),1])))
    return chosen, solve(chosen), solve(0), sensitivity


def total_metrics(flow, kw):
    return rounded(dict(net_customer_kw=kw.sum(), source_kw=flow['source_kva'].real,
        source_kvar=flow['source_kva'].imag, line_loss_kw=flow['line_loss'].sum(),
        service_core_loss_kw=flow['service_core'].sum().real, service_load_loss_kw=flow['service_series'].sum().real,
        station_core_loss_kw=flow['station_core'].real, station_load_loss_kw=flow['station_series'].real,
        total_transformer_loss_kw=(flow['service_core'].sum()+flow['service_series'].sum()
                + flow['station_core']+flow['station_series']).real,
        total_network_loss_kw=flow['allocations'].sum(),
        bus_v_on_120_base=flow['station_bus_pu']*120))


def tx_row(tx, case, tap, core, winding, loading, hv, lv, ideal, split, hv_phase=None):
    if hv_phase is None:
        primary = voltage_extremes(hv,False)
    else:
        # Only the single primary winding is connected on a 14.4 kV residential bank.
        supply = abs(hv[hv_phase]-hv[3])
        primary = (supply,supply,'','')
    output = voltage_extremes(lv,split)
    reference = voltage_extremes(ideal,split)
    # Pair each actual leg with its own no-series-impedance voltage at this tap and HV.
    legs = [0,1] if split else [0,1,2]
    difference = [100*(1-abs(lv[i]-lv[3])/abs(ideal[i]-ideal[3])) for i in legs]
    pairs = [(0,1)] if split else [(0,1),(1,2),(2,0)]
    difference += [100*(1-abs(lv[i]-lv[j])/abs(ideal[i]-ideal[j])) for i,j in pairs]
    row = dict(transformer_id=tx,case=case,station_tap_position=tap,station_boost_pct=tap*STEP_PCT,
               core_loss_kw=core.real,load_loss_kw=winding.real,total_loss_kw=core.real+winding.real,
               magnetizing_kvar=core.imag,leakage_kvar=winding.imag,loading_pct=loading,
               max_winding_voltage_drop_pct=max(difference), max_winding_voltage_rise_pct=-min(difference))
    for prefix, values in [('primary_',primary),('secondary_',output),('ideal_secondary_',reference)]:
        row.update({prefix+k:v for k,v in zip(VFIELDS,values)})
    return rounded(row)


def run(hue_dir):
    services,segments,volts,_ = read_network()
    ratings, active, ports, pf, snapshots = case_inputs(services,hue_dir)
    pars = {r['transformer_id']:r for r in table(HERE/'transformer-electrical-parameters.csv')}
    prior = {r['meter_id']:r for r in table(HERE/'meter-voltage-loss.csv')}
    station_sizing = json.loads((HERE/'West Hydro transformer sizing.json').read_text())['electrical_design']
    if float(pars[STATION]['rated_kva']) != 1000*station_sizing['transformer_nameplate_mva']:
        raise ValueError('Station parameter and sizing registers differ')
    for tx,r in ratings.items():
        if float(pars[tx]['rated_kva']) != float(r['nameplate_kva']):
            raise ValueError(f'{tx} parameter and service sizing registers differ')
    phases = primary_assignment(ratings)
    net = TransformerNetwork(services,segments,phases,volts,pars,STATION)
    ideal_pars = {tx: dict(r, rated_load_loss_w=0, no_load_loss_w=0, impedance_pct=0,
                           excitation_current_pct='') for tx,r in pars.items()}
    ideal_net = TransformerNetwork(services,segments,phases,volts,ideal_pars,STATION)
    z, amp = registered_lines(segments)
    limits = np.array([NORMAL_RANGE[int(r['secondary_voltage_ll_v'])] for r in services])
    h01 = next(i for i,s in enumerate(services) if s['customer_id']=='SYN-H01')
    tx_h01 = net.tx_ids.index(services[h01]['transformer_id'])
    meters, assets = [], []
    summary = dict(model_version='WestHydro-TransformerFlow-v1', station_transformer_id=STATION, meter_count=len(services),
        service_transformer_count=len(net.tx_ids), conductor_count=len(segments),
        operating_boundary='Balanced stiff 60 kV source through common T1, F1/F2 conductors and 18 service banks to billing meters.',
        voltage_control=dict(setpoint_v_on_120_base=SETPOINT,half_band_v=HALF_BAND,step_pct=STEP_PCT,
             minimum_tap=-MAX_TAP,maximum_tap=MAX_TAP,initial_tap_per_case=0,service_tap_pct=0,
             reference_setpoint_v_on_120_base=REFERENCE_LTC[0],reference_half_band_v=REFERENCE_LTC[1],
             sensing='Arithmetic mean of the three LV bus line-to-ground RMS magnitudes on a 120 V base. Ganged tap stops at the first position in band from neutral. The sensitivity lists all other attainable settled taps in the band.'),
        normal_range_v={str(k):dict(zip(VFIELDS,v)) for k,v in NORMAL_RANGE.items()},
        assumptions=[
            'Constant PQ demands on the installed conductors and fixed residential primary phases. The two dated cases reuse the earlier HUE-proxy peak loads for design comparisons. The DS21 chronological release supplies the fixed-clock electrical peaks with the released minute home meters.',
            'Service core shunt at the actual primary winding voltage, admittance proportional to rated core wattage. T1 excitation is upstream of its tap at fixed 60 kV. A blank excitation current omits magnetizing vars.',
            'Leakage impedance uses rated load loss and percent impedance on each unit or whole-bank kVA base, at fixed test temperature. The model holds ohmic leakage impedance constant on the nominal secondary base across the tap range.',
            'Three-phase units use zero-shift equivalent with independent phases and solidly referenced source neutral, no mutual or separate zero-sequence impedance. Winding/group-specific zero-sequence data are unavailable. Residential centre taps reproduce full-winding short-circuit impedance and one-hot 120 V equivalent 0.75R + j0.60X on the half-bank kVA base (Bussmann/IEEE data).',
            'Conductor and series winding losses are allocated in proportion to the absolute downstream current on each physical branch or winding. Service core loss is split equally among connected meters and station core among all 59 meters. Core current contributions use the same equal shares.',
            'Loading is the highest current on a secondary line or residential half winding as a percentage of its continuous nominal current at rated voltage, excluding the separate core shunt. Positive drop measures the lowest per-unit meter voltage against nominal; positive rise measures the highest. Source-to-meter drop and rise use the ideal secondary voltage at the actual T1 tap to show physical changes independently from nominal offsets.',
            'The four steady-state points do not simulate LTC delays, switching history, thermal transients, harmonics, secondary service taps, station auxiliaries, or minute-by-minute annual loss energy.'],
        source_timestamps_utc={k:v['utc'] for k,v in snapshots.items()},
        equipment_revision='Four F2 residential pole units resized after the initial DS21 winding-current check',
        input_sha256={p:sha256(HERE/p) for p in ('transformer-electrical-parameters.csv','service-transformer-ratings.csv','f2-transformer-resize.csv',
                          'feeder-conductors.csv','feeder-conductor-summary.json','meter-voltage-loss.csv','West Hydro transformer sizing.json')},
        cases={})
    hv_station = np.array([1,np.exp(-2j*np.pi/3),np.exp(-4j*np.pi/3),0]) * (
        station_sizing['transmission_nominal_kv_ll']*1000/np.sqrt(3))
    for case, kw in active.items():
        # With zero series impedance, zero shunt admittance and nominal tap this model must exactly
        # recover the independently published conductor-only results at every meter.
        ideal_flow = ideal_net.solve(z,kw,pf,ports[case],0)
        for i,svc in enumerate(services):
            record = prior[svc['meter_id']]
            baseline = [float(record[case+'_meter_'+key]) for key in VFIELDS]
            if not np.allclose(ideal_flow['values'][i],baseline,rtol=0,atol=0.00002):
                raise ValueError(f"{svc['meter_id']}: ideal-transformer limit differs in {case}")
            if abs(ideal_flow['allocations'][i,0] - float(record[case+'_allocated_loss_kw'])) > .000005:
                raise ValueError(f"{svc['meter_id']}: ideal-transformer line loss differs in {case}")
        tap, f, neutral, sensitivity = solve_control(net,z,kw,pf,ports[case],limits)
        passes, neutral_passes = check_bands(f['values'],limits), check_bands(neutral['values'],limits)
        reference_tap, reference_flow, _, reference_band = solve_control(
            net,z,kw,pf,ports[case],limits,*REFERENCE_LTC)
        if any(r['outside_normal'] for r in sensitivity):
            raise ValueError(f'{case}: an admissible West Hydro tap violates normal service limits')
        hv = np.empty_like(net.bus)
        # Service groups need not be consecutive in the original network order.
        for j,m in enumerate(net.members):
            hv[m] = f['primary'][j]
        ideal = net.secondary_source(hv)[net.first]
        transformer_rows = [tx_row(STATION,case,tap,f['station_core'],f['station_series'],f['station_loading'],
                                    hv_station,f['bus'],f['source'],False)]
        for j,tx in enumerate(net.tx_ids):
            i = net.first[j]
            transformer_rows.append(tx_row(tx,case,tap,f['service_core'][j],f['service_series'][j],
                f['service_loading'][j],f['primary'][j],f['secondary'][j],ideal[j],net.split[i],
                net.winding[i] if net.split[i] else None))
        assets.extend(transformer_rows)
        case_meters = []
        for i, s in enumerate(services):
            old = prior[s['meter_id']]
            old_kw = float(old[case+'_kw']) * (-1 if case=='export' else 1)
            if abs(old_kw - kw[i]) > .00001:
                raise ValueError(f"{s['meter_id']} {case}: customer load differs from conductor-only baseline")
            row = dict(meter_id=s['meter_id'],customer_id=s['customer_id'],feeder_id=s['feeder_id'],
                       transformer_id=s['transformer_id'],case=case,station_tap_position=tap,
                       station_boost_pct=tap*STEP_PCT,import_kw=kw[i])
            for j,label in enumerate(VFIELDS):
                row['meter_'+label] = f['values'][i,j]
                row['neutral_tap_'+label] = neutral['values'][i,j]
                row['conductor_only_'+label] = float(old[case+'_meter_'+label])
            source_gain = 1 + tap*STEP_PCT/100
            row.update(drop_pct=f['drop'][i],rise_pct=f['rise'][i],within_normal_range=bool(passes[i]),
                       source_to_meter_drop_pct=100*(1 - (1-f['drop'][i]/100)/source_gain),
                       source_to_meter_rise_pct=100*((1+f['rise'][i]/100)/source_gain - 1),
                       neutral_tap_drop_pct=neutral['drop'][i],neutral_tap_rise_pct=neutral['rise'][i],
                       neutral_tap_within_normal_range=bool(neutral_passes[i]),conductor_only_drop_pct=float(old[case+'_drop_pct']),
                       conductor_only_rise_pct=float(old[case+'_rise_pct']))
            row.update(dict(zip(ALLOCATIONS, f['allocations'][i])))
            row['total_allocated_loss_kw'] = f['allocations'][i].sum()
            case_meters.append(rounded(row))
        meters.extend(case_meters)
        worst_drop, worst_rise = int(np.argmax(f['drop'])), int(np.argmax(f['rise']))
        feeders = {}
        for feeder in ('F1','F2'):
            met_idxs = [i for i,r in enumerate(services) if r['feeder_id']==feeder]
            spans = [i for i,e in enumerate(segments) if e['feeder_id']==feeder]
            txs = [j for j,tx in enumerate(net.tx_ids) if ratings[tx]['feeder_id']==feeder]
            losses = f['allocations'][met_idxs].sum(axis=0)
            worst = max(met_idxs,key=lambda i:f['drop'][i])
            highest = max(met_idxs,key=lambda i:f['rise'][i])
            feeders[feeder] = rounded(dict(net_customer_kw=kw[met_idxs].sum(),
                line_loss_kw=f['line_loss'][spans].sum(), service_core_loss_kw=f['service_core'][txs].real.sum(),
                service_load_loss_kw=f['service_series'][txs].real.sum(), allocated_station_core_loss_kw=losses[3],
                allocated_station_load_loss_kw=losses[4], source_kw_including_allocated_t1=kw[met_idxs].sum()+losses.sum(),
                worst_drop_pct=f['drop'][worst],worst_drop_meter=services[worst]['meter_id'],
                worst_rise_pct=f['rise'][highest],worst_rise_meter=services[highest]['meter_id']))
        summary['cases'][case] = dict(station_tap_position=tap,station_boost_pct=tap*STEP_PCT,feeders=feeders,
            **total_metrics(f,kw),bus_ln_v=dict(zip('ABC',np.abs(f['bus'][:3]).round(6))),
            meters_within_normal_range=int(sum(passes)),
            meters_outside_normal_range=[s['meter_id'] for s,v in zip(services,passes) if not v],
            worst_drop_pct=round(float(f['drop'][worst_drop]),6),worst_drop_meter=services[worst_drop]['meter_id'],
            worst_rise_pct=round(float(f['rise'][worst_rise]),6),worst_rise_meter=services[worst_rise]['meter_id'],
            max_conductor_loading_pct=round(float(100*np.max(f['currents']/amp)),6),
            neutral_tap=dict(**total_metrics(neutral,kw),meters_within_normal_range=int(sum(neutral_passes)),
                meters_outside_normal_range=[s['meter_id'] for s,v in zip(services,neutral_passes) if not v]),
            in_band_tap_sensitivity=sensitivity,
            bc_hydro_reference_control=dict(neutral_start_tap=reference_tap,
                alderbank_h01_min_ln_v=round(float(reference_flow['values'][h01,0]),6),
                in_band_tap_sensitivity=reference_band),
            alderbank_h01=case_meters[h01],
            alderbank_h01_service_terminal=transformer_rows[tx_h01+1])
    return {'transformer-meter-results.csv':csv_text(meters), 'transformer-operating-results.csv':csv_text(assets),
            'transformer-flow-summary.json':json.dumps(summary,ensure_ascii=False,indent=2,allow_nan=False)+'\n'}


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hue-dir',required=True,type=Path)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    for path,data in run(args.hue_dir).items():
        dest = HERE/path
        if args.check:
            if dest.read_text(encoding='utf-8') != data:
                raise ValueError(f'{path} differs from reproducible result')
        else:
            dest.write_text(data,encoding='utf-8')
    print('Verified T1 and 18 service transformers to 59 meters across four operating cases.')
