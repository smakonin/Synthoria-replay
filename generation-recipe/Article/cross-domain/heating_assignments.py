"""Explicit synthetic heating-efficiency assignments for all Synthoria homes.

Equipment presence and operating histories come from the approved workbook and
existing native run. The fuel-conversion efficiencies below are declared design
choices, not recovered ratings of HUE donor appliances.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DEFAULT_OUTPUT = HERE / 'township-inputs'
HEAT_COP_T = [-24., -15., -2., 2., 8., 15.]
HEAT_COP = [1.4, 1.8, 2.5, 2.8, 3.4, 4.0]
EFFICIENCIES = {'boiler': .85, 'furnace': .90, 'fireplace': .70}
NR_CAN_GAS = 'https://publications.gc.ca/collections/collection_2013/rncan-nrcan/M143-2-9-2012-eng.pdf#page=31'
NR_CAN_FIREPLACE = 'https://prod-natural-resources.azure.cloud.nrcan-rncan.gc.ca/energy-efficiency/energy-star/all-about-gas-fireplaces'
STRATIFIED_PARAMETERS = {'nodes':40,'substeps':24,'sensor_fraction':.3,
    'heated_fraction':.2,'jet_fraction':.2,'flue_fraction':0.,'aspect_ratio':2.5,
    'conductivity_W_m_K':.6}


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _end_use(home_id, role, kind, count=1):
    base = {'home_id':home_id, 'role':role, 'count':count,
            'status':'assigned synthetic design', 'actual_source_efficiency':None}
    if kind == 'Natural gas boiler':
        return {**base, 'technology':'modern conventional non-condensing gas hot-water boiler',
                'end_use_class':'boiler', 'efficiency_kind':'effective useful-heat/HHV-fuel ratio',
                'efficiency':EFFICIENCIES['boiler'], 'fuel':'natural gas', 'basis':'HHV', 'source_url':NR_CAN_GAS}
    if kind == 'Natural gas furnace':
        return {**base, 'technology':'modern condensing natural gas furnace',
                'end_use_class':'furnace', 'efficiency_kind':'effective useful-heat/HHV-fuel ratio',
                'efficiency':EFFICIENCIES['furnace'], 'fuel':'natural gas', 'basis':'HHV', 'source_url':NR_CAN_GAS}
    if kind == 'Gas fireplace':
        return {**base, 'technology':'efficient heating gas fireplace',
                'end_use_class':'fireplace', 'efficiency_kind':'effective useful-heat/HHV-fuel ratio',
                'efficiency':EFFICIENCIES['fireplace'], 'fuel':'natural gas', 'basis':'HHV',
                'delivered_BTU_per_hour_per_unit':15000, 'source_url':NR_CAN_FIREPLACE}
    if kind == 'Heat pump':
        return {**base, 'technology':'air-source heat pump', 'end_use_class':'air_source_heat_pump',
                'efficiency_kind':'temperature-dependent COP', 'efficiency':None,
                'curve_temperature_C':HEAT_COP_T, 'curve_COP':HEAT_COP,
                'fuel':'electricity', 'basis':'heat/electric input', 'source_url':''}
    if kind == 'Geothermal':
        return {**base, 'technology':'ground-source heat pump', 'end_use_class':'ground_source_heat_pump',
                'efficiency_kind':'fixed heating COP', 'efficiency':3.5,
                'fuel':'electricity', 'basis':'heat/electric input', 'source_url':''}
    if kind in ['Electric baseboard','Electric radiant','Electric fireplace']:
        return {**base, 'technology':kind.lower(), 'end_use_class':'electric_resistance',
                'efficiency_kind':'useful heat/electric input ratio', 'efficiency':1.0,
                'fuel':'electricity', 'basis':'heat/electric input', 'source_url':''}
    raise ValueError(f'Unknown installed heating equipment {kind!r} in {home_id}')


def home_assignment(home_id, record):
    h = record.get('values', record)
    primary, backup = h['Primary heating'], h['Backup heating']
    equipment = [_end_use(home_id, 'primary', primary)]
    if backup in ['Natural gas boiler','Natural gas furnace','Heat pump','Gas fireplace']:
        equipment.append(_end_use(home_id,'supplemental',backup))
    elif backup == 'Electric radiant + electric baseboard':
        equipment += [_end_use(home_id,'supplemental','Electric radiant'), _end_use(home_id,'supplemental','Electric baseboard')]
    elif backup == '1 electric fireplace + 2 gas fireplaces':
        equipment += [_end_use(home_id,'supplemental','Electric fireplace'), _end_use(home_id,'supplemental','Gas fireplace',2)]
    elif backup != 'None':
        raise ValueError(f'Unknown supplemental equipment {backup!r} in {home_id}')
    dhw = {'home_id':home_id, 'role':'domestic_water_heating', 'count':1,
           'technology':'natural gas storage-tank water heater', 'end_use_class':'water_heater',
           'efficiency_kind':'confirmed burner-to-water recovery ratio', 'efficiency':float(h['Confirmed water heater recovery efficiency']),
           'fuel':'natural gas', 'basis':'HHV fuel input', 'status':'confirmed workbook design',
           'actual_source_efficiency':None, 'source_url':'Design/western-gas.md'}
    if str(h.get('Confirmed hot water tank model','')).startswith('Stratified'):
        capacity=float(h['Confirmed hot water tank capacity (L)'])
        base_capacity=float(h['Confirmed standby coefficient base group (pre-upgrade tank size in L)'])
        rate=float(h['Confirmed water heater burner input (BTU/h)'])
        ua=float(h['Confirmed tank standby heat-loss coefficient (W/K)'])
        eta=float(h['Confirmed water heater recovery efficiency'])
        assert eta==.78 and capacity in [100,125,150,175,200]
        dhw.update(efficiency_kind='gross burner-to-water transfer ratio',
            status='approved stratified workbook design',capacity_L=capacity,
            base_capacity_L=base_capacity,burner_input_BTU_h=rate,UA_W_per_K=ua,
            tank_model='stratified finite-volume',storage_setpoint_C=60.,restart_C=55.,
            initial_nodes_C=60.,initial_burner_on=False,
            standby_scaling_rule='UA_base * (current_capacity_L / base_capacity_L)^(2/3)',
            upgrade_status='approved capacity upgrade; burner unchanged' if capacity!=base_capacity else 'capacity and burner retained',
            model_parameters={**STRATIFIED_PARAMETERS,'capacity_L':capacity,'rated_BTU_h':rate,'eta':eta,'ua_W_K':ua},
            substep_seconds=2.5,geometry_status='synthetic cylindrical geometry; not an identified donor product')
    installed={e['end_use_class'] for e in equipment}
    gas_efficiency={kind:(value if kind in installed else None) for kind,value in EFFICIENCIES.items()}
    return {'home_id':home_id, 'primary_heating':primary, 'supplemental_heating':backup,
            'status':'explicit synthetic equipment assignments', 'equipment':equipment,
            'water_heater':dhw, 'gas_efficiency_HHV':gas_efficiency,
            'actual_source_make_model_efficiency':'unknown; not inferred from envelope or income',
            'cooking_gas_input':'existing native gas_range_input_W; no efficiency conversion or extra cooking draw'}


def build(records, output=DEFAULT_OUTPUT, source_workbook=None):
    output = Path(output); output.mkdir(parents=True,exist_ok=True)
    if set(records) != {f'SYN-H{x:02}' for x in range(1,57)}:
        raise ValueError('Heating assignment register requires exactly SYN-H01 through SYN-H56')
    assignments = {hid:home_assignment(hid,records[hid]) for hid in sorted(records)}
    assert next(e for e in assignments['SYN-H05']['equipment'] if e['end_use_class']=='boiler')['efficiency']==.85
    source = Path(source_workbook) if source_workbook else ROOT / 'final_dataset/Synthoria Home Inputs.xlsx'
    register = {
        'schema_version':2, 'assigned_on':'2026-12-05', 'home_count':56,
        'scope':'Synthetic efficiency assignments, fixed throughout 2015–2017; actual source appliance efficiencies remain unknown.',
        'policy':{
            'boiler':{'eta_HHV':.85, 'technology':'modern conventional non-condensing boiler'},
            'furnace':{'eta_HHV':.90, 'technology':'modern condensing furnace'},
            'gas_fireplace':{'eta_HHV':.70, 'technology':'efficient heating fireplace'},
            'electric_resistance':{'useful_heat_per_electric_input':1.0},
            'ground_source_heat_pump':{'heating_COP':3.5},
            'air_source_heat_pump':{'temperature_C':HEAT_COP_T,'COP':HEAT_COP,'interpolation':'linear, endpoint holds'},
            'domestic_water_heater':{'gross_burner_to_water_ratio':.78,
                'status':'approved workbook design; original burner inputs preserved',
                'stratified_parameters':STRATIFIED_PARAMETERS,'substep_seconds':2.5,
                'initial_temperature_C':60.,'initial_burner_on':False,
                'thermostat_restart_C':55.,'thermostat_stop_C':60.,
                'standby_scaling':'UA_base * (current/base tank volume)^(2/3); unchanged aspect ratio and insulation U',
                'inlet_outlet':'bottom cold inlet, top hot outlet; conservative equal-volume displacement',
                'mixing':'lower20% inlet region during draws, then conservative inversion mixing',
                'time_input':'Saved minute requests and indoor/inlet values held constant within each minute; 24 substeps per minute',
                'provenance':'Eight capacity upgrades and all 56 stratified tanks approved 5 December 2026; original mixed-model pilot retained separately'}},
        'interpretation':'Gas values are effective useful-heat/HHV-fuel ratios motivated by period-appropriate engineering examples. They are not certified AFUE or FE ratings, on-cycle measurements or observed donor efficiencies. Existing useful heat is held fixed; aggregate conversion losses are represented by the ratio without extra standby, cycling or distribution fuel.',
        'sources':[
            {'title':'NRCan, Heating with Gas, revised October2012','url':NR_CAN_GAS,
             'supports':'Contemporary boiler and furnace seasonal-efficiency context; AFUE is distinct from steady-state efficiency.'},
            {'title':'NRCan, All About Gas Fireplaces, archived publication text','url':NR_CAN_FIREPLACE,
             'supports':'Appendix Example3 explicitly uses a70%-efficient natural gas fireplace. This is a scenario benchmark, not evidence for any donor fireplace.'},
            {'path':str(source.relative_to(ROOT)) if source.is_relative_to(ROOT) else str(source),'sha256':sha(source),
             'supports':'Installed primary/supplemental heating and existing COP/recovery assumptions.'}],
        'homes':assignments, 'code_sha256':sha(Path(__file__))}
    (output/'heating-efficiency-assignments.json').write_text(json.dumps(register,indent=2)+'\n')
    columns=['timestamp_utc','datetime_local','home_id','role','technology','end_use_class','count','efficiency_kind','efficiency','basis','fuel','status','actual_source_efficiency','source_url','curve_temperature_C','curve_COP',
             'capacity_L','base_capacity_L','burner_input_BTU_h','UA_W_per_K','tank_model','storage_setpoint_C','restart_C','substep_seconds','standby_scaling_rule','upgrade_status']
    columns+=['model_'+k for k in STRATIFIED_PARAMETERS]
    with (output/'heating-efficiency-assignments.csv').open('w',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader()
        for assignment in assignments.values():
            for item in assignment['equipment']+[assignment['water_heater']]:
                row={k:item.get(k,'') for k in columns}
                row.update(timestamp_utc='2015-01-01T08:00:00Z',datetime_local='2015-01-01 00:00:00-08:00')
                for k,v in item.get('model_parameters',{}).items():
                    if 'model_'+k in columns:row['model_'+k]=v
                for k in ['curve_temperature_C','curve_COP']:
                    if row[k]:row[k]=json.dumps(row[k])
                writer.writerow(row)
    return register


def load(home_id, path=DEFAULT_OUTPUT/'heating-efficiency-assignments.json'):
    data=json.loads(Path(path).read_text())
    if home_id not in data['homes']:
        raise ValueError(f'No heating assignment for {home_id}')
    return data['homes'][home_id]


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--records',type=Path)
    parser.add_argument('--output',type=Path,default=DEFAULT_OUTPUT);args=parser.parse_args()
    if args.records:
        records=json.loads(args.records.read_text())
        records=records.get('homes',records)
    else:
        sys.path.append('/Users/stephen/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/lib/python3.12/site-packages')
        sys.path.insert(0,str(ROOT/'Article/pilot/2026-12-04-households'))
        from generate_household_loads import inputs
        records=inputs()
    result=build(records,args.output)
    counts={kind:sum(e['count'] for a in result['homes'].values() for e in a['equipment'] if e['end_use_class']==kind)
            for kind in ['boiler','furnace','fireplace','air_source_heat_pump','ground_source_heat_pump','electric_resistance']}
    print(json.dumps({'home_count':56,'installed_heating_equipment_counts':counts},indent=2))
