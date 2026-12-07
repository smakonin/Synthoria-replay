"""Itemized residential utility costs for all Synthoria homes, 2015-2017.

The historical rate arithmetic is shared with the audited H05 implementation.
Only identity, equipment/service eligibility and source paths are generalized.
Private water has no CCID toll; unmodelled private-supply costs are not imputed.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil
import sys

from h05_bills import (CENT, D, END, LOCAL, START, ZERO, check_reference_calculations,
                       digest, electricity_bill, gas_bill, money, months, prefix,
                       rate_for, residential_rates, write_csv)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = ROOT/'final_dataset/household-utility-bills'
CACHE = ROOT/'Article/.build/township-utilities-bills/electricity-cache'
HOMES = [f'SYN-H{i:02d}' for i in range(1,57)]
FIELDS = ['gross_demand_kWh','pv_generation_kWh','grid_import_kWh',
          'grid_export_kWh','net_meter_kWh']
DAYS = [START+timedelta(days=i) for i in range((END-START).days)]


def home_values(record):
    return record.get('values',record)


def load_records(path=None):
    if path is not None:
        data=json.loads(Path(path).read_text())
        return data.get('households',data)
    # Explicitly provided snapshots are preferred by the township orchestrator.
    # Standalone use retains the exact production workbook reader.
    try:
        import openpyxl  # noqa:F401
    except ModuleNotFoundError:
        sys.path.append('/Users/stephen/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/lib/python3.12/site-packages')
    sys.path.insert(0,str(ROOT/'Article/pilot/2026-12-04-households'))
    from generate_household_loads import inputs
    return inputs()


def electricity_daily(home_id, cache_directory=CACHE):
    """Read exact exported strings into Decimal, preserving H05 cent parity."""
    source=ROOT/f'final_dataset/household-electricity/{home_id}-quarter-hour-energy.csv'
    checksum=digest(source)
    cache_directory=Path(cache_directory)
    cache_directory.mkdir(parents=True,exist_ok=True)
    target=cache_directory/f'{home_id}-electricity-daily.json'
    if target.exists():
        saved=json.loads(target.read_text())
        if saved['source_sha256']==checksum and saved['quarter_hour_rows']==105216:
            daily={date.fromisoformat(r['date_local']):{k:D(r[k]) for k in FIELDS} for r in saved['days']}
            if sorted(daily)==DAYS:
                return daily,{'path':str(source.relative_to(ROOT)),'sha256':checksum,'rows':105216}
    sums=defaultdict(lambda:dict.fromkeys(FIELDS,ZERO))
    counts=Counter()
    previous=None
    n=0
    with source.open() as f:
        reader=csv.DictReader(f)
        if reader.fieldnames[:2]!=['timestamp_utc','datetime_local']:
            raise ValueError(f'{home_id}: timestamp prefixes missing')
        for row in reader:
            utc=datetime.fromisoformat(row['timestamp_utc'].replace('Z','+00:00'))
            local=datetime.fromisoformat(row['datetime_local'])
            if local.utcoffset()!=timedelta(hours=-8) or utc!=local:
                raise ValueError(f'{home_id}: inconsistent quarter-hour clock')
            if previous is None:
                if local!=datetime.combine(START,time(),LOCAL):
                    raise ValueError(f'{home_id}: unexpected source start')
            elif utc-previous!=timedelta(minutes=15):
                raise ValueError(f'{home_id}: missing or duplicate quarter-hour')
            previous=utc
            day=local.date()
            counts[day]+=1
            for key in FIELDS:
                v=D(row[key])
                if not v.is_finite() or (key!='net_meter_kWh' and v<0):
                    raise ValueError(f'{home_id}: invalid {key} on {day}')
                sums[day][key]+=v
            n+=1
    if n!=105216 or sorted(sums)!=DAYS or set(counts.values())!={96}:
        raise ValueError(f'{home_id}: incomplete quarter-hour coverage')
    for day,v in sums.items():
        if abs(v['net_meter_kWh']-v['grid_import_kWh']+v['grid_export_kWh'])>D('.000001'):
            raise ValueError(f'{home_id}: energy identity failed on {day}')
    saved={'home_id':home_id,'source':str(source.relative_to(ROOT)),
           'source_sha256':checksum,'quarter_hour_rows':n,
           'days':[{'date_local':str(d),**{k:str(v[k]) for k in FIELDS}} for d,v in sorted(sums.items())]}
    target.write_text(json.dumps(saved,indent=2)+'\n')
    return dict(sums),{'path':str(source.relative_to(ROOT)),'sha256':checksum,'rows':n}


def gas_daily(home_id, gas_directory):
    source=Path(gas_directory)/'gas-daily.csv'
    provenance=Path(gas_directory)/'gas-provenance.json'
    if provenance.exists() and json.loads(provenance.read_text()).get('home_id')!=home_id:
        raise ValueError(f'{home_id}: gas provenance belongs to another household')
    with source.open() as f:
        reader=csv.DictReader(f)
        if reader.fieldnames[:2]!=['timestamp_utc','datetime_local']:
            raise ValueError(f'{home_id}: gas timestamp prefixes missing')
        data=list(reader)
    if len(data)!=1096 or [date.fromisoformat(r['date_local']) for r in data]!=DAYS:
        raise ValueError(f'{home_id}: gas requires all1096 consecutive service days')
    values={}
    for day,row in zip(DAYS,data):
        if row['timestamp_utc']!=prefix(day)['timestamp_utc'] or datetime.fromisoformat(row['datetime_local'])!=datetime.combine(day,time(),LOCAL):
            raise ValueError(f'{home_id}: gas service-date clock mismatch on {day}')
        value=D(row['total_gas_GJ'])
        if not value.is_finite() or value<0:
            raise ValueError(f'{home_id}: invalid/missing daily gas on {day}')
        values[day]=value
    try:
        relative=str(source.resolve().relative_to(ROOT))
    except ValueError:
        relative=str(source.resolve())
    return values,{'path':relative,'sha256':digest(source),'rows':len(data)}


def service_metadata(home_id, record):
    h=home_values(record)
    if h.get('Synthoria home ID')!=home_id:
        raise ValueError(f'Wrong household metadata for {home_id}')
    water=h.get('Water supply')
    if water not in ['Community surface water','Private surface diversion']:
        raise ValueError(f'{home_id}: unresolved water service {water!r}')
    gas=h.get('Gas service')
    if gas!='Yes':
        raise ValueError(f'{home_id}: this release expects the approved connected gas account')
    pv=h.get('PV installed')
    if pv not in ['Yes','No']:
        raise ValueError(f'{home_id}: unresolved PV assignment {pv!r}')
    income=h.get('2015 gross household income (CAD)')
    if income is None or not D(str(income)).is_finite() or D(str(income))<0:
        raise ValueError(f'{home_id}: missing/invalid income metadata')
    occupations=[]
    for adult in record.get('adult_records',[]):
        v=adult.get('values',adult)
        for key in ['Occupation or main activity','Occupation / role','Occupation','Occupation / main activity','Main occupation / role']:
            if v.get(key):
                occupations.append(str(v[key]));break
    return {**prefix(START),'home_id':home_id,'electricity_account_id':f'WH-{home_id}',
            'electricity_rate_schedule':'1101+1289' if pv=='Yes' else '1101',
            'pv_net_metering':pv=='Yes','gas_account_id':f'WG-{home_id}','gas_rate_schedule':'RS1',
            'water_supply':water,'ccid_account_id':f'CCID-{home_id}' if water=='Community surface water' else '',
            'ccid_fee_applies':water=='Community surface water',
            'private_water_cost_scope':'not modelled' if water=='Private surface diversion' else 'not applicable',
            'income_reference_year':2015,'gross_household_income_cad':D(str(income)),
            'income_currency':'nominal CAD','adult_occupations':'; '.join(occupations),
            'billing_calendar':'monthly calendar periods; annual water fee',
            'generation_bank_initial_kWh':ZERO,'net_meter_connection_anniversary':'January1' if pv=='Yes' else 'not applicable'}


def generate_home(home_id, record, gas_directory=None, cache_directory=CACHE, *, electricity_only=False):
    account=service_metadata(home_id,record)
    daily,esource=electricity_daily(home_id,cache_directory)
    rates=residential_rates()
    has_pv=account['pv_net_metering']
    if not has_pv and any(v['pv_generation_kWh']!=0 or v['grid_export_kWh']!=0 for v in daily.values()):
        raise ValueError(f'{home_id}: non-PV account has generation/export; resolve tariff eligibility')
    elec=[]
    bank=ZERO
    for start,end in months():
        days=[start+timedelta(days=i) for i in range((end-start).days)]
        v={k:sum(daily[d][k] for d in days) for k in FIELDS}
        row=electricity_bill(start,end,v['grid_import_kWh'],v['grid_export_kWh'],bank,
                             anniversary=has_pv and start.month==12,rates=rates)
        row.update(home_id=home_id,account_id=f'WH-{home_id}',rate_schedule=account['electricity_rate_schedule'])
        if not has_pv:
            row['billing_basis']='calendar-month RS1101 service cost; no generation bank'
        row['gross_demand_kWh']=v['gross_demand_kWh']
        row['pv_generation_kWh']=v['pv_generation_kWh']
        assert row['generation_bank_close_kWh']==bank+row['generation_bank_deposit_kWh']-row['generation_bank_withdrawal_kWh']-row['generation_bank_settled_kWh']
        items=['basic_cad','step1_energy_cad','step2_energy_cad','rate_rider_cad','gst_cad','pst_cad','clean_energy_levy_cad']
        assert row['total_cad']==sum(row[k] for k in items)
        assert row['billed_energy_kWh']==row['step1_billed_kWh']+row['step2_billed_kWh']
        assert row['net_service_cost_cad']==row['total_cad']-row['annual_surplus_payment_cad']
        if not has_pv:
            assert all(row[k]==0 for k in ['generation_bank_open_kWh','generation_bank_deposit_kWh','generation_bank_withdrawal_kWh','generation_bank_settled_kWh','generation_bank_close_kWh','annual_surplus_payment_cad'])
        bank=row['generation_bank_close_kWh'];elec.append(row)
    for year in [2015,2016,2017]:
        year_rows=[r for r in elec if r['service_start_local'].startswith(str(year))]
        assert year_rows[0]['generation_bank_open_kWh']==0 and year_rows[-1]['generation_bank_close_kWh']==0
        assert abs(sum(r['net_energy_kWh'] for r in year_rows)-sum(r['billed_energy_kWh']-r['generation_bank_settled_kWh'] for r in year_rows))<D('.000000001')
    assert all(rate_for(day,rates) for day in DAYS)
    gas=[];gsource=None
    if not electricity_only:
        if gas_directory is None:raise ValueError(f'{home_id}: gas directory is required')
        gdaily,gsource=gas_daily(home_id,gas_directory)
        for start,end in months():
            values=[gdaily[start+timedelta(days=i)] for i in range((end-start).days)]
            bill=gas_bill(start,values)
            row={**prefix(start),'home_id':home_id,'account_id':f'WG-{home_id}','utility':'gas','rate_schedule':'RS1',
                 'service_start_local':str(start),'service_end_exclusive_local':str(end),
                 'service_days':bill.pop('days'),'currency':'nominal CAD','consumption_GJ':bill.pop('consumption_gj')}
            row.update({k if k.endswith('_cad') else k+'_cad':v for k,v in bill.items()})
            row['net_service_cost_cad']=row['total_cad']
            row['billing_basis']='monthly service-period costs; final dated rates including 2015 true-up'
            row['rate_source_url']='Design/western-gas-rates.csv; per-row regulator sources'
            assert row['total_cad']==sum(v for k,v in row.items() if k.endswith('_cad') and k not in ['total_cad','net_service_cost_cad'])
            assert row['consumption_GJ']==sum(values)
            gas.append(row)
    with (ROOT/'Design/ccid-water-rates.csv').open() as f:
        fees={int(r['year']):r for r in csv.DictReader(f)}
    water=[]
    for year in [2015,2016,2017]:
        connected=account['ccid_fee_applies']
        fee=money(D(fees[year]['annual_household_cad'])) if connected else money(ZERO)
        row={**prefix(date(year,1,1)),'home_id':home_id,
             'account_id':f'CCID-{home_id}' if connected else f'PRIVATE-WATER-{home_id}',
             'utility':'water','rate_schedule':'annual dwelling toll' if connected else 'not a CCID account',
             'service_start_local':f'{year}-01-01','service_end_exclusive_local':f'{year+1}-01-01',
             'service_days':(date(year+1,1,1)-date(year,1,1)).days,'currency':'nominal CAD',
             'annual_fee_cad':fee,'volumetric_charge_cad':money(ZERO),'gst_cad':money(ZERO),'pst_cad':money(ZERO),
             'total_cad':fee,'net_service_cost_cad':fee,
             'billing_basis':'flat annual unbottled-water toll; domestic+irrigation; excludes separate land tax' if connected else 'zero CCID fee; private supply capital and operating costs are not modelled',
             'rate_source_url':'Design/ccid-water-rates.csv;2016-2017 scenario carry-forward' if connected else 'approved household service assignment; no CCID account'}
        water.append(row)
    all_rows=sorted(elec+gas+water,key=lambda r:(r['service_start_local'],r['utility']))
    annual=[]
    if not electricity_only:
        for year in [2015,2016,2017]:
            selected=[r for r in all_rows if r['service_start_local'].startswith(str(year))]
            row={**prefix(date(year,1,1)),'home_id':home_id,'service_year':year,'currency':'nominal CAD'}
            for utility in ['electricity','gas','water']:
                row[utility+'_billed_cad']=sum(r['total_cad'] for r in selected if r['utility']==utility)
            row['electricity_surplus_payment_cad']=sum(r['annual_surplus_payment_cad'] for r in selected if r['utility']=='electricity')
            row['net_utility_service_cost_cad']=sum(r['net_service_cost_cad'] for r in selected)
            row['income_reference_year']=account['income_reference_year']
            row['gross_household_income_cad']=account['gross_household_income_cad']
            row['private_water_cost_scope']=account['private_water_cost_scope']
            annual.append(row)
    proof={'home_id':home_id,'electricity_rows':36,'gas_rows':len(gas),'water_rows':3,
           'quarter_hour_rows':105216,'daily_dates':1096,
           'household_input_sha256':hashlib.sha256(json.dumps(record,sort_keys=True,default=str).encode()).hexdigest(),
           'source_electricity':esource,'source_gas':gsource,
           'checks':{'all_months_and_days':True,'meter_energy_identity':True,'electricity_credit_bank':True,
                     'electricity_line_item_sums':True,'gas_line_item_sums':not electricity_only,
                     'daily_rate_coverage':True,'private_no_CCID_toll':True,'non_PV_no_bank_or_payment':True}}
    return {'bills':all_rows,'electricity':elec,'gas':gas,'water':water,'annual':annual,
            'account':account,'electricity_daily':[{**prefix(d),'home_id':home_id,'date_local':str(d),**v} for d,v in sorted(daily.items())],
            'validation':proof}


def _gas_directory(gas_dirs, home_id):
    if isinstance(gas_dirs,dict):return Path(gas_dirs[home_id])
    base=Path(gas_dirs)
    candidates=[base/home_id,base/home_id.replace('SYN-H','H')]
    if base.name in [home_id,home_id.replace('SYN-H','H')]:candidates.append(base)
    for candidate in candidates:
        if (candidate/'gas-daily.csv').exists():return candidate
    raise FileNotFoundError(f'{home_id}: gas-daily.csv not found beneath {base}')


def _h05_parity(result, utilities=None):
    """Compare every field present in the frozen, independently audited H05 bill rows."""
    path=HERE/'H05/utility-bills.csv'
    if not path.exists():raise FileNotFoundError('H05 parity reference missing')
    with path.open() as f:reference=list(csv.DictReader(f))
    old={(r['service_start_local'],r['utility']):r for r in reference if utilities is None or r['utility'] in utilities}
    current={(r['service_start_local'],r['utility']):r for r in result['bills'] if utilities is None or r['utility'] in utilities}
    assert set(old)==set(current)
    for key,row in old.items():
        for name,value in row.items():
            # Combined registers have blank fields belonging to another utility.
            actual=current[key].get(name,'')
            if str(actual)!=value:raise AssertionError((key,name,value,actual))
    return True


def generate(home_ids=None, gas_dirs=None, output=OUT, records=None,
             electricity_cache=CACHE, *, electricity_only=False):
    home_ids=HOMES if home_ids is None else list(home_ids)
    if len(set(home_ids))!=len(home_ids) or any(h not in HOMES for h in home_ids):
        raise ValueError('Expected unique registered household IDs')
    if records is None:records=load_records()
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    checks=check_reference_calculations()
    results=[]
    for home in home_ids:
        gd=None if electricity_only else _gas_directory(gas_dirs,home)
        result=generate_home(home,records[home],gd,electricity_cache,electricity_only=electricity_only)
        if home=='SYN-H05' and not electricity_only:
            if str(records[home].get('values',records[home]).get('Confirmed hot water tank model','')).startswith('Stratified'):
                checks['H05_all_39_electricity_and_water_bill_rows_identical']=_h05_parity(result,{'electricity','water'})
                checks['H05_gas_recomputed_from_approved_stratified_daily_fuel']=True
            else:checks['H05_all_75_bill_fields_identical']=_h05_parity(result)
        results.append(result)
        print(json.dumps({'home_id':home,'electricity_months':36,'gas_months':len(result['gas']),
                          'CCID':result['account']['ccid_fee_applies']}),flush=True)
    joined=lambda key:[r for result in results for r in result[key]]
    for key,name in [('bills','utility-bills.csv'),('electricity','electricity-bills.csv'),
                     ('water','water-bills.csv'),('account','utility-accounts.csv')]:
        data=[r['account'] for r in results] if key=='account' else joined(key)
        write_csv(output/name,data)
    write_csv(output/'electricity-daily.csv',joined('electricity_daily'))
    if not electricity_only:
        write_csv(output/'gas-bills.csv',joined('gas'))
        write_csv(output/'utility-bills-annual.csv',joined('annual'))
        assert len(joined('bills'))==75*len(home_ids)
    else:assert len(joined('bills'))==39*len(home_ids)
    if set(home_ids)==set(HOMES):
        assert sum(r['account']['ccid_fee_applies'] for r in results)==56
        for year in [2015,2016,2017]:
            assert sum(r['total_cad'] for r in joined('water') if r['service_start_local']==f'{year}-01-01')==D(11200)
        checks['56_CCID_accounts']=True
        checks['annual_CCID_tolls_CAD11200_each_year']=True
    for source in ['west-hydro-residential-rates.csv','bill-source-register.csv','billing-source-provenance.json']:
        shutil.copy2(HERE/'rates'/source,output/source)
    expected=len(home_ids)
    report={'scope':'2015–2017 synthetic household service-period costs','home_ids':home_ids,
            'electricity_bill_rows':36*expected,'gas_bill_rows':0 if electricity_only else 36*expected,
            'water_fee_rows':3*expected,'combined_bill_rows':len(joined('bills')),
            'annual_rows':0 if electricity_only else 3*expected,'household_accounts':expected,
            'clock':'UTC service-period starts; human-readable fixed UTC-08:00 local time; exclusive ends',
            'checks':checks,'homes':[r['validation'] for r in results],
            'assumptions':[
                'Calendar-month electricity/gas costs; accounts connected and paid on time throughout2015–2017.',
                'PV homes use RS1289 netting, empty opening bank and January connection anniversary with December annual residual-bank purchase. Non-PV homes use RS1101 without credits or payments.',
                'Gas uses actual daily generated fuel and the effective historical RS1 tariff including carbon,ICEandGST; residential PST/franchise fee are zero.',
                'When approved stratified tank metadata is supplied, H05 electricity and water retain exact reference rows; its gas bills use the regenerated daily fuel rather than the original mixed-tank demonstration.',
                '56 district dwellings each payCAD200/year including domestic and irrigation use.',
                '2016–2017 water tolls carry forward the approved2015analogue. Separate land tax and connection/late-payment fees are excluded.',
                'Every monetary category rounds half up to cents before totaling. Annual PV purchase is separate from charges, not an invented daily export revenue.',
                'Household income remains nominal2015metadata, linked byhomeID. No affordability or causal income-demand claim is inferred.'
            ],
            'common_source_sha256':{str(p.relative_to(ROOT)):digest(p) for p in [Path(__file__),HERE/'h05_bills.py',HERE/'rates/west-hydro-residential-rates.csv',HERE/'rates/billing-source-provenance.json',ROOT/'Design/western_gas_model.py',ROOT/'Design/western-gas-rates.csv',ROOT/'Design/ccid-water-rates.csv']}}
    (output/'billing-validation.json').write_text(json.dumps(report,indent=2,default=str)+'\n')
    (output/'README.txt').write_text(('PARTIAL ELECTRICITY/WATER BUILD: gas bills have not been generated.\n\n' if electricity_only else '')+'''Synthoria residential utility service-period costs, 2015-2017

Each CSV begins with timestamp_utc and human-readable datetime_local. They
identify service-period starts on the fixed UTC-08:00 clock, not invoice issue,
due or cash-payment dates. End dates are exclusive. Costs are nominal CAD.

utility-bills.csv combines 36 electricity months, 36 gas months and three water
years per household. Separate utility registers contain the same records.
utility-bills-annual.csv sums rounded monthly/annual charges and reports annual
electricity surplus purchase separately, then net service costs. It links the
household's nominal 2015 gross income, retaining its reference year; no ratio or
affordability inference is asserted. utility-accounts.csv records service and
PV eligibility, account IDs, income and assigned adult occupations.

Electricity uses the dated historical residential block tariff, 5% rider and
GST. PV households have monthly import/export netting, an empty initial kWh
bank and a January connection anniversary with December surplus settlement.
Annual residual bank purchases are separate from charges. Physical exports
are not immediate cash payments. Non-PV households have no net-metering bank
or purchase payments. Gas uses generated daily GJ and the historical RS1
components, carbon, ICE levy and GST. Residential PST/franchise fees are zero.

56 CCID households each pay CAD200 per calendar year for domestic and outdoor
water. The approved 2016-2017 amounts carry forward the 2015 analogue.
Separate land tax, connection and late-payment charges are outside scope.

Each monetary category rounds half up to cents before totaling. The rate and
source snapshots are included. billing-validation.json records input hashes,
home-by-home coverage/checks, scope and account assumptions. The gas and water
tariffs are also in the final_dataset root. Electricity-daily.csv contains
actual directional quantities, without inventing a daily bill.

Reproduce with Article/cross-domain/township_bills.py and the archived household
metadata, quarter-hour electricity and complete generated daily gas inputs.
''')
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--homes',nargs='+',default=HOMES)
    parser.add_argument('--records-json',type=Path)
    parser.add_argument('--gas-root',type=Path)
    parser.add_argument('--output',type=Path,default=OUT)
    parser.add_argument('--electricity-cache',type=Path,default=CACHE)
    parser.add_argument('--prepare-electricity',action='store_true')
    parser.add_argument('--electricity-only',action='store_true')
    args=parser.parse_args()
    if args.prepare_electricity:
        for home in args.homes:
            _,proof=electricity_daily(home,args.electricity_cache)
            print(json.dumps({'home_id':home,**proof}),flush=True)
    else:
        if not args.electricity_only and args.gas_root is None:parser.error('--gas-root is required')
        generate(args.homes,args.gas_root,args.output,load_records(args.records_json),args.electricity_cache,electricity_only=args.electricity_only)
