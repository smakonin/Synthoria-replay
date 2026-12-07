"""Extract the current H05 worked example from the 56-home stratified run.

The archived mixed-tank H05 experiment is retained unchanged. This bridge uses
the frozen full-release generation and independently audited service-period
bills, rather than running the legacy single-home generator again.
"""
from pathlib import Path
from decimal import Decimal, ROUND_HALF_UP
import csv
import hashlib
import json

import numpy as np
import pandas as pd

from boiler_config import load_boiler_assignment

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
RUN=ROOT/'.private/stratified-utilities-run'
STAGE=RUN/'release-staging'
HOME=RUN/'homes/SYN-H05'
FIG=ROOT/'Article/figures/h05-cross-domain-data'
N=1096*1440


def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def read_bills(name):
    with (STAGE/'household-utility-bills'/name).open() as f:
        return [r for r in csv.DictReader(f) if r['home_id']=='SYN-H05']


def main():
    with np.load(HOME/'water-request-minute.npz') as z:
        w={k:z[k] for k in z.files if z[k].ndim}
    with np.load(HOME/'gas-results.npz') as z:g={k:z[k] for k in z.files}
    validation=json.loads((HOME/'gas-validation.json').read_text())
    readback=json.loads((STAGE/'household-utility-bills/independent-billing-checks.json').read_text())
    assert readback['all_line_items_and_credit_banks_match']
    assert np.array_equal(g['mean_tank_start_C'][1:],g['mean_tank_end_C'][:-1])
    assert np.allclose(g['total_gas_GJ'],g['space_heating_gas_GJ']+g['dhw_gas_GJ']+g['cooking_gas_GJ'],rtol=0,atol=1e-14)
    assert np.all(g['tank_draw_L']<=w['domestic_L']+1e-8)
    assert np.max(np.abs(g['balance_residual_kJ']))<1e-7
    boiler=load_boiler_assignment();eta=float(boiler['efficiency_HHV'])
    assert eta==.85
    assert np.allclose(g['boiler_gas_GJ']*eta*1e6,g['boiler_useful_heat_kJ'],rtol=1e-12,atol=1e-8)
    elec,gas,water=[read_bills(x+'-bills.csv') for x in ['electricity','gas','water']]
    assert list(map(len,[elec,gas,water]))==[36,36,3]
    for r in gas:
        a=int((np.datetime64(r['service_start_local'])-np.datetime64('2015-01-01'))/np.timedelta64(1,'D'))*1440
        b=int((np.datetime64(r['service_end_exclusive_local'])-np.datetime64('2015-01-01'))/np.timedelta64(1,'D'))*1440
        assert np.isclose(float(r['consumption_GJ']),g['total_gas_GJ'][a:b].sum(),rtol=1e-12,atol=1e-12)
    em=next(r for r in elec if r['service_start_local']=='2017-05-01')
    gm=next(r for r in gas if r['service_start_local']=='2017-05-01')
    wm=next(r for r in water if r['service_start_local']=='2017-01-01')
    D=Decimal;money=lambda v:v.quantize(D('.01'),rounding=ROUND_HALF_UP)
    q=D(gm['consumption_GJ'])
    purchase=sum([money(D('.389')*31),money(q*D('4.299')),money(q*D('.811')),money(q*D('2.050'))])
    carbon=money(q*D('1.4898'))
    assert purchase+carbon+money(purchase*D('.004'))+money((purchase+carbon)*D('.05'))==D(gm['total_cad'])
    offset=int((np.datetime64('2017-05-24')-np.datetime64('2015-01-01'))/np.timedelta64(1,'D'))*1440
    sel=slice(offset,offset+1440)
    # Irrigation extract is already independently checked and stays unchanged.
    yard=pd.read_csv(FIG/'irrigation.csv')
    assert len(yard)==1440
    irrigation=yard['irrigation_litres'].to_numpy(float)
    selected={'timestamp_utc':yard.timestamp_utc,'datetime_local':yard.datetime_local,
      'domestic_water_L':w['domestic_L'][sel],'irrigation_water_L':irrigation,
      'total_water_L':w['domestic_L'][sel]+irrigation,'tank_draw_L':g['tank_draw_L'][sel],
      'space_heating_gas_GJ':g['space_heating_gas_GJ'][sel],
      'water_heater_gas_GJ':g['dhw_gas_GJ'][sel],
      'cooking_gas_GJ':g['cooking_gas_GJ'][sel],'total_gas_GJ':g['total_gas_GJ'][sel]}
    for k in ['mean_tank_start_C','mean_tank_end_C','outlet_start_C','outlet_end_C','sensor_start_C','sensor_end_C']:
        selected[k]=g[k][sel]
    for k in ['shower_L','bath_L','toilet_L','bathroom_tap_L','kitchen_tap_L','washer_L','dishwasher_L','manual_dishwashing_L']:
        selected[k]=w[k][sel]
    pd.DataFrame(selected).to_csv(FIG/'multiutility.csv',index=False,float_format='%.15g')
    summary={'home_id':'SYN-H05','date_local':'2017-05-24',
      'water_L':{'domestic_L':float(w['domestic_L'][sel].sum()),'irrigation_L':float(irrigation.sum()),
        'total_L':float(w['domestic_L'][sel].sum()+irrigation.sum()),'tank_draw_L':float(g['tank_draw_L'][sel].sum())},
      'gas_GJ':{k:float(g[k][sel].sum()) for k in ['total_gas_GJ','boiler_gas_GJ','dhw_gas_GJ','cooking_gas_GJ']},
      'bills':{
        'electricity':{'total_CAD':em['total_cad'],'period':'May 2017',
          'detail_1':'Basic + rider + GST; 0 billed kWh',
          'detail_2':f"Bank closes {float(em['generation_bank_close_kWh']):.1f} kWh; no May payout",'source_row':em},
        'gas':{'total_CAD':gm['total_cad'],'period':'May 2017',
          'detail_1':f"{float(gm['consumption_GJ']):.3f} GJ; basic + usage",'detail_2':'Includes carbon, ICE levy and GST','source_row':gm},
        'water':{'total_CAD':wm['total_cad'],'period':'Calendar year 2017','source_row':wm}},
      'checks':{'minute_energy_residual':True,'gas_enduse_balance':True,'tank_mean_continuity':True,
        'withdrawal_is_domestic_subset':True,'boiler_efficiency_matches_assignment':True,
        'all56_independent_bill_audit_pass':True,'H05_all_monthly_gas_quantities':True,'independent_May_gas_bill':True},
      'max_abs_saved_heat_residual_kJ':float(np.max(np.abs(g['balance_residual_kJ']))),
      'boiler_efficiency_HHV_scenario':eta,'boiler_assignment':boiler,
      'water_heater_model':validation['tank_parameters'],
      'scope':'Current 56-home release extract. Legacy single-home mixed-tank outputs remain archived.',
      'source_sha256':{str(p.relative_to(ROOT)):sha(p) for p in [HOME/'gas-results.npz',HOME/'water-request-minute.npz',STAGE/'household-utility-bills/gas-bills.csv',FIG/'irrigation.csv']},
      'assembler_sha256':sha(Path(__file__))}
    (FIG/'completion-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps({'water_L':summary['water_L'],'gas_GJ':summary['gas_GJ'],
      'May_gas_CAD':gm['total_cad'],'checks':summary['checks']},indent=2))


if __name__=='__main__':main()
