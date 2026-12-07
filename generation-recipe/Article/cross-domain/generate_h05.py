"""Run/reconcile H05 water, gas and bills, and prepare Figure 9 inputs.

python Article/cross-domain/generate_h05.py --assemble-only
python Article/cross-domain/generate_h05.py                 # full regeneration

This package is a single-home scenario candidate. It does not assert completion
of the corresponding 56-home release families.
"""
from pathlib import Path
import argparse
import csv
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import subprocess
import sys

import numpy as np
import pandas as pd

from boiler_config import ASSIGNMENT, load_boiler_assignment

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = HERE / 'H05'
FIG = ROOT / 'Article/figures/h05-cross-domain-data'
N = 1096 * 1440
START = np.datetime64('2015-01-01T08:00:00')


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def clocks(start=0, stop=N):
    t = START + np.arange(start, stop) * np.timedelta64(1,'m')
    return (np.datetime_as_string(t,unit='s',timezone='UTC'),
            np.char.add(np.char.replace(np.datetime_as_string(t-np.timedelta64(8,'h'),unit='s'),'T',' '),'-08:00'))


def rows(path):
    with path.open() as f:
        return list(csv.DictReader(f))


def write_manifest():
    paths=sorted(p for p in OUT.iterdir() if p.is_file() and p.suffix in ['.csv','.json','.npz','.txt'] and p.name!='file-manifest.json')
    manifest={'files':[{ 'path':str(p.relative_to(ROOT)),'bytes':p.stat().st_size,'sha256':sha(p)} for p in paths],
              'code_sha256':{p.name:sha(p) for p in HERE.glob('*.py')},
              'rate_sources_sha256':{p.name:sha(p) for p in (HERE/'rates').iterdir() if p.is_file()}}
    (OUT/'file-manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')


def reconcile():
    boiler_assignment = load_boiler_assignment()
    boiler_efficiency = float(boiler_assignment['efficiency_HHV'])
    if not np.isfinite(boiler_efficiency) or not 0 < boiler_efficiency <= 1:
        raise ValueError('Assigned boiler efficiency must be finite and in (0,1].')
    gas_validation = json.loads((OUT/'gas-validation.json').read_text())
    generated_efficiency = float(gas_validation['boiler_efficiency_HHV_scenario'])
    if not np.isclose(generated_efficiency, boiler_efficiency, rtol=0, atol=1e-12):
        raise ValueError(
            f'Stale H05 gas outputs: generated efficiency {generated_efficiency:g} '
            f'differs from assignment {boiler_efficiency:g}; regenerate gas and bills.'
        )
    if gas_validation.get('boiler_assignment_sha256') != sha(ASSIGNMENT):
        raise ValueError('Gas provenance uses an obsolete boiler assignment; regenerate gas and bills.')
    with np.load(OUT/'water-request-minute.npz') as z:
        w = {k:z[k] for k in z.files}
    with np.load(OUT/'gas-results.npz') as z:
        g = {k:z[k] for k in z.files}
    assert all(a.shape==(N,) for a in w.values() if a.ndim)
    assert all(a.shape==(N,) for a in g.values() if a.ndim)
    assert np.allclose(w['domestic_L'], sum(w[k] for k in ['shower_L','toilet_L','bathroom_tap_L','kitchen_tap_L','washer_L','dishwasher_L']))
    assert np.allclose(g['total_gas_GJ'], sum(g[k] for k in ['boiler_gas_GJ','dhw_gas_GJ','cooking_gas_GJ']))
    assert np.array_equal(g['tank_start_C'][1:],g['tank_end_C'][:-1])
    # Independent first-law calculation from the stored source quantities.
    thermal_delta = 150 * 4.186 * (g['tank_end_C']-g['tank_start_C'])
    thermal_expected = (.78*g['dhw_gas_GJ']*1e6
                        -3.7*(g['tank_start_C']-g['indoor_C'])*.06
                        +4.186*g['tank_draw_L']*(g['inlet_C']-g['tank_start_C']))
    heat_error = float(np.max(np.abs(thermal_delta-thermal_expected)))
    assert heat_error < 1e-8
    assert np.all(g['tank_draw_L'] <= w['domestic_L']+1e-8)
    assert np.all(g['tank_draw_L'] <= 150)
    assert not g['warm40_target_missed'].any() and not g['washer30_target_missed'].any()
    assert np.allclose(g['boiler_gas_GJ']*boiler_efficiency*1e6,g['boiler_useful_heat_kJ'])

    # Recover this parcel once; household and parcel are different accounting keys.
    source = ROOT/'final_dataset/lawn-water/parcel-minute-litres.csv.gz'
    irrigation = pd.read_csv(source,usecols=['timestamp','PJ-P05B'])
    assert len(irrigation)==N
    utc, local = clocks()
    assert pd.DatetimeIndex(pd.to_datetime(irrigation.timestamp,utc=True)).equals(pd.DatetimeIndex(pd.to_datetime(utc,utc=True)))
    yard = irrigation['PJ-P05B'].to_numpy(float)
    assert np.isfinite(yard).all() and (yard>=0).all()
    total = w['domestic_L']+yard
    for filename, series in [('water-total-minute.csv',total),('water-tank-withdrawal-minute.csv',g['tank_draw_L'])]:
        with (OUT/filename).open('w') as f:
            for a in range(0,N,64000):
                b=min(N,a+64000)
                pd.DataFrame({'timestamp_utc':utc[a:b],'datetime_local':local[a:b],
                              'SYN-H05':series[a:b]}).to_csv(f,index=False,header=a==0,float_format='%.12f')
    daily = {'timestamp_utc':utc[::1440],'datetime_local':local[::1440]}
    for key,series in [('domestic_water_L',w['domestic_L']),('irrigation_water_L',yard),
                       ('total_water_L',total),('tank_draw_L',g['tank_draw_L']),
                       ('direct_cold_supply_L',total-g['tank_draw_L'])]:
        daily[key]=series.reshape(1096,1440).sum(axis=1)
    daily_frame=pd.DataFrame(daily)
    daily_frame.to_csv(OUT/'water-meter-daily.csv',index=False,float_format='%.12f')

    elec,gas,water=[rows(OUT/name) for name in ['electricity-bills.csv','gas-bills.csv','water-bills.csv']]
    assert (len(elec),len(gas),len(water))==(36,36,3)
    D=Decimal
    # Reconcile all electricity credit-bank and displayed line-item balances.
    previous=D(0)
    for r in elec:
        q=lambda k:D(r[k])
        assert q('generation_bank_open_kWh')==previous
        assert q('generation_bank_close_kWh')==previous+q('generation_bank_deposit_kWh')-q('generation_bank_withdrawal_kWh')-q('generation_bank_settled_kWh')
        assert q('grid_import_kWh')-q('grid_export_kWh')==q('net_energy_kWh')
        assert q('billed_energy_kWh')==q('step1_billed_kWh')+q('step2_billed_kWh')
        line=sum(q(k) for k in ['basic_cad','step1_energy_cad','step2_energy_cad','rate_rider_cad','gst_cad','pst_cad','clean_energy_levy_cad'])
        assert line==q('total_cad')
        previous=q('generation_bank_close_kWh')
    for r in gas:
        line=sum(D(v) for k,v in r.items() if k.endswith('_cad') and k not in ['total_cad','net_service_cost_cad'])
        assert line==D(r['total_cad'])
        a=int((np.datetime64(r['service_start_local'])-np.datetime64('2015-01-01'))/np.timedelta64(1,'D'))*1440
        b=int((np.datetime64(r['service_end_exclusive_local'])-np.datetime64('2015-01-01'))/np.timedelta64(1,'D'))*1440
        assert np.isclose(float(r['consumption_GJ']),g['total_gas_GJ'][a:b].sum(),rtol=1e-12,atol=1e-12), 'Stale gas bill consumption'
    assert all(D(r['total_cad'])==200 and D(r['volumetric_charge_cad'])==0 for r in water)
    em=next(r for r in elec if r['service_start_local']=='2017-05-01')
    gm=next(r for r in gas if r['service_start_local']=='2017-05-01')
    wm=next(r for r in water if r['service_start_local']=='2017-01-01')
    # Independent May 2017 gas bill using the historical daily/component rates.
    qty=D(gm['consumption_GJ'])
    money=lambda v:v.quantize(D('.01'),rounding=ROUND_HALF_UP)
    purchase_parts=[money(D('.389')*31),money(qty*D('4.299')),
                    money(qty*D('.811')),money(qty*D('2.050'))]
    purchase=sum(purchase_parts)
    carbon=money(qty*D('1.4898'))
    may_gas_expected=purchase+carbon+money(purchase*D('.004'))+money((purchase+carbon)*D('.05'))
    assert may_gas_expected==D(gm['total_cad'])

    offset=int((np.datetime64('2017-05-24')-np.datetime64('2015-01-01'))/np.timedelta64(1,'D'))*1440
    sel=slice(offset,offset+1440)
    selected={'timestamp_utc':utc[sel],'datetime_local':local[sel],
              'domestic_water_L':w['domestic_L'][sel], 'irrigation_water_L':yard[sel],
              'total_water_L':total[sel], 'tank_draw_L':g['tank_draw_L'][sel],
              'space_heating_gas_GJ':g['boiler_gas_GJ'][sel],
              'water_heater_gas_GJ':g['dhw_gas_GJ'][sel],
              'cooking_gas_GJ':g['cooking_gas_GJ'][sel], 'total_gas_GJ':g['total_gas_GJ'][sel],
              'tank_start_C':g['tank_start_C'][sel],'tank_end_C':g['tank_end_C'][sel]}
    selected.update({k:w[k][sel] for k in ['shower_L','toilet_L','bathroom_tap_L','kitchen_tap_L','washer_L','dishwasher_L']})
    pd.DataFrame(selected).to_csv(FIG/'multiutility.csv',index=False,float_format='%.15g')
    water_day={k:float(np.sum(a[sel])) for k,a in [('domestic_L',w['domestic_L']),('irrigation_L',yard),('total_L',total),('tank_draw_L',g['tank_draw_L'])]}
    gas_day={k:float(g[k][sel].sum()) for k in ['total_gas_GJ','boiler_gas_GJ','dhw_gas_GJ','cooking_gas_GJ']}
    summary={'home_id':'SYN-H05','date_local':'2017-05-24','water_L':water_day,'gas_GJ':gas_day,
             'bills':{
                 'electricity':{'total_CAD':em['total_cad'],'period':'May 2017',
                                'detail_1':'Basic + rider + GST; 0 billed kWh',
                                'detail_2':f"Bank closes {float(em['generation_bank_close_kWh']):.1f} kWh; no May payout",'source_row':em},
                 'gas':{'total_CAD':gm['total_cad'],'period':'May 2017',
                        'detail_1':f"{float(gm['consumption_GJ']):.3f} GJ; basic + usage",
                        'detail_2':'Includes carbon, ICE levy and GST','source_row':gm},
                 'water':{'total_CAD':wm['total_cad'],'period':'Calendar year 2017','source_row':wm}},
             'checks':{'all_minute_heat_balance':True,'water_enduse_sum':True,
                       'all_gas_enduse_sums':True,'continuous_tank_state':True,
                       'gas_efficiency_matches_assignment':True,
                       'all_bills_line_items':True,'all_months_credit_bank':True,
                       'independent_May_gas_bill':True},
             'max_abs_independent_heat_residual_kJ':heat_error,
             'boiler_efficiency_HHV_scenario':boiler_efficiency,
             'boiler_assignment':boiler_assignment,
             'provenance_files':['water-generation.json','gas-provenance.json','gas-validation.json','bill-validation.json']}
    (FIG/'completion-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    (OUT/'cross-domain-validation.json').write_text(json.dumps(summary,indent=2)+'\n')
    schema={'scope':'SYN-H05 only; three-year cross-domain scenario candidate',
            'clock':'UTC interval starts and fixed UTC-08:00 local time',
            'start_utc':'2015-01-01T08:00:00Z','end_exclusive_utc':'2018-01-01T08:00:00Z',
            'minute_rows':N,'days':1096,'home_id':'SYN-H05','parcel_id':'PJ-P05B',
            'water_total':'One home column, litres in each minute (numeric L/min); includes indoor use and this parcel irrigation once.',
            'tank_withdrawal':'Subset of domestic use; not added again to water-total.',
            'gas':'GJ of fuel input per minute, separately boiler/DHW/cooking. Temperature and heat-balance columns retain their own C/kJ units.',
            'bills':'Nominal CAD; timestamps are service-period starts. Monthly electricity/gas, annual water. Generation-bank kWh are not cash; December annual purchase is separate.',
            'boiler_efficiency_HHV_scenario':boiler_efficiency,
            'boiler_assignment':boiler_assignment,
            'limits':['H05 completion does not complete DS13–DS15 for all56homes.',
                      f'Constant boiler useful-heat-to-fuel-input ratio {boiler_efficiency:g} on an HHV basis; assignment technology, decision status and source-measurement status are recorded in boiler_assignment. No additional cycling or distribution loss is applied.',
                      'Indoor temperatures remain fixed; no DHW standby feedback to HVAC.',
                      'Water-fixture model covers the declared activities, with zero leaks and no unlisted discretionary use.',
                      'One final dishwasher5L fill falls outside2017 and is retained as censored carryover in the ledger.',
                      'These checks verify scenario consistency, not independent household realism.'],
            'sources':{str(source.relative_to(ROOT)):sha(source)}}
    (OUT/'schema-and-scope.json').write_text(json.dumps(schema,indent=2)+'\n')
    write_manifest()
    print(json.dumps({'water_day':water_day,'gas_day':gas_day,'May_electricity_CAD':em['total_cad'],
                      'May_gas_CAD':gm['total_cad'],'annual_water_CAD':wm['total_cad'],
                      'checks':summary['checks']},indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--assemble-only',action='store_true')
    parser.add_argument('--manifest-only',action='store_true')
    args=parser.parse_args()
    if args.manifest_only:
        write_manifest()
        sys.exit(0)
    if not args.assemble_only:
        for script in ['h05_water.py','h05_gas.py','h05_bills.py']:
            subprocess.run([sys.executable,str(HERE/script)],check=True,cwd=ROOT)
    reconcile()
