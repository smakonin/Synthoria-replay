"""Itemized service-period bills for Synthoria's H05 worked example.

Run from anywhere with Python 3. Input quantities are synthetic records. This
module produces scenario service-period costs, not historic utility cash invoices.
"""
from __future__ import annotations

import argparse
import calendar
import csv
import hashlib
import json
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
OUT = HERE / 'H05'
RATES = HERE / 'rates'
sys.path.insert(0, str(ROOT))
from Design.western_gas_model import bill as gas_bill

D = Decimal
ZERO = D('0')
CENT = D('.01')
LOCAL = timezone(timedelta(hours=-8))
START, END = date(2015, 1, 1), date(2018, 1, 1)
HOME = 'SYN-H05'


def money(x):
    return D(x).quantize(CENT, rounding=ROUND_HALF_UP)


def prefix(day):
    t = datetime.combine(day, time(), LOCAL)
    return {'timestamp_utc':t.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'datetime_local':t.isoformat(sep=' ')}


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def write_csv(path, rows):
    if not rows:
        raise ValueError('Cannot export an empty bill register')
    columns = list(dict.fromkeys(k for row in rows for k in row))
    with path.open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=columns)
        w.writeheader()
        w.writerows(rows)


def residential_rates():
    with (RATES / 'west-hydro-residential-rates.csv').open() as f:
        return list(csv.DictReader(f))


def rate_for(day, rates):
    found = [r for r in rates if date.fromisoformat(r['effective_from']) <= day < date.fromisoformat(r['effective_until_exclusive'])]
    if len(found) != 1:
        raise ValueError(f'Expected exactly one electricity tariff on {day}; found {len(found)}')
    return found[0]


def electricity_bill(start, end, imported, exported, opening_bank=ZERO,
                     *, anniversary=False, rates=None):
    """Monthly netting followed by kWh bank withdrawal, then RS1101 blocks.

    Bounds are local service dates, end exclusive. Production periods are whole
    calendar months. Mixed-rate periods must be split at tariff boundaries rather
    than averaging prices. This prevents a silently invented rate-change rule.
    """
    days = (end - start).days
    imported, exported, opening_bank = map(D, (imported, exported, opening_bank))
    if days < 1 or any(not x.is_finite() or x < 0 for x in [imported,exported,opening_bank]):
        raise ValueError('Finite nonnegative quantities and a positive service period are required')
    rates = residential_rates() if rates is None else rates
    r = rate_for(start, rates)
    if rate_for(end - timedelta(days=1), rates) != r:
        raise ValueError('Split the electricity service period at the effective-date boundary')
    net = imported - exported
    deposited = max(-net, ZERO)
    withdrawn = min(max(net, ZERO), opening_bank)
    billed = max(net - withdrawn, ZERO)
    pre_settlement_bank = opening_bank + deposited - withdrawn
    settled = pre_settlement_bank if anniversary else ZERO
    closing = pre_settlement_bank - settled
    # Published daily equivalent of the historic675kWh/month allowance. Retain
    # the utility's explicit22.1918constant rather than rederive its rounding.
    threshold = D(r['step1_kwh_per_day']) * days
    step1 = min(billed, threshold)
    step2 = billed - step1
    charges = {
        'basic_cad':money(D(r['basic_cad_per_day']) * days),
        'step1_energy_cad':money(step1 * D(r['step1_cad_per_kwh'])),
        'step2_energy_cad':money(step2 * D(r['step2_cad_per_kwh'])),
    }
    purchase = sum(charges.values())
    charges['rate_rider_cad'] = money(purchase * D(r['rate_rider_fraction']))
    charges['gst_cad'] = money((purchase + charges['rate_rider_cad']) * D(r['gst_fraction']))
    charges['pst_cad'] = money(ZERO)
    charges['clean_energy_levy_cad'] = money(ZERO)
    total = sum(charges.values())
    purchase_payment = money(settled * D(r['annual_surplus_cad_per_kwh']))
    return {
        **prefix(start), 'home_id':HOME, 'account_id':'WH-SYN-H05',
        'utility':'electricity', 'rate_schedule':'1101+1289',
        'service_start_local':str(start), 'service_end_exclusive_local':str(end),
        'service_days':days, 'currency':'nominal CAD',
        'grid_import_kWh':imported, 'grid_export_kWh':exported, 'net_energy_kWh':net,
        'generation_bank_open_kWh':opening_bank, 'generation_bank_deposit_kWh':deposited,
        'generation_bank_withdrawal_kWh':withdrawn,
        'generation_bank_settled_kWh':settled, 'generation_bank_close_kWh':closing,
        'billed_energy_kWh':billed, 'step1_threshold_kWh':threshold,
        'step1_billed_kWh':step1, 'step2_billed_kWh':step2, **charges,
        'total_cad':total, 'annual_surplus_payment_cad':purchase_payment,
        'net_service_cost_cad':total - purchase_payment,
        'billing_basis':'calendar-month service cost; kWh bank; annual December settlement',
        'tariff_effective_from':r['effective_from'], 'rate_source_url':r['source_url'],
    }


def electricity_daily():
    path = ROOT / 'final_dataset/household-electricity/SYN-H05-quarter-hour-energy.csv'
    fields = ['gross_demand_kWh','pv_generation_kWh','grid_import_kWh','grid_export_kWh','net_meter_kWh']
    sums = defaultdict(lambda:dict.fromkeys(fields,ZERO))
    previous = None
    n = 0
    with path.open() as f:
        for row in csv.DictReader(f):
            utc = datetime.fromisoformat(row['timestamp_utc'].replace('Z','+00:00'))
            loc = datetime.fromisoformat(row['datetime_local'])
            if loc.utcoffset() != timedelta(hours=-8) or utc != loc:
                raise ValueError('Quarter-hour source has an inconsistent clock')
            if previous is not None and utc - previous != timedelta(minutes=15):
                raise ValueError('Quarter-hour source has a missing or duplicate interval')
            if previous is None and loc.date() != START:
                raise ValueError('Unexpected electricity source start')
            previous = utc
            day = loc.date()
            for k in fields:
                value = D(row[k])
                if not value.is_finite() or (k != 'net_meter_kWh' and value < 0):
                    raise ValueError(f'Invalid energy {day} {k}')
                sums[day][k] += value
            n += 1
    if n != (END - START).days * 96 or sorted(sums) != [START + timedelta(days=i) for i in range((END - START).days)]:
        raise ValueError('Electricity input does not cover every 2015-2017 interval')
    for day, v in sums.items():
        if abs(v['net_meter_kWh'] - v['grid_import_kWh'] + v['grid_export_kWh']) > D('0.000001'):
            raise ValueError(f'Energy balance failed on {day}')
    return sums, path


def months():
    for year in range(2015,2018):
        for month in range(1,13):
            start = date(year,month,1)
            end = date(year+1,1,1) if month == 12 else date(year,month+1,1)
            yield start,end


def check_reference_calculations():
    # Published BCH sample invoice: 62 days in May-Jul2015, imports1200,
    # exports200, bank100, billed900kWh -> CAD91.14 including rider/GST.
    sample = electricity_bill(date(2015,5,6),date(2015,7,7),D(1200),D(200),D(100))
    assert sample['billed_energy_kWh'] == 900
    assert sample['basic_cad'] == D('10.94')
    assert sample['step1_energy_cad'] == D('71.73')
    assert sample['rate_rider_cad'] == D('4.13')
    assert sample['gst_cad'] == D('4.34')
    assert sample['total_cad'] == D('91.14')
    # Real bank carry-over, withdrawal, annual purchase, minimum basic bill.
    a = electricity_bill(date(2017,5,1),date(2017,6,1),D(100),D(250))
    assert a['generation_bank_close_kWh'] == 150 and a['billed_energy_kWh'] == 0
    b = electricity_bill(date(2017,6,1),date(2017,7,1),D(200),D(100),D(150))
    assert b['generation_bank_close_kWh'] == 50 and b['billed_energy_kWh'] == 0
    c = electricity_bill(date(2017,12,1),date(2018,1,1),D(0),D(0),D(50),anniversary=True)
    assert c['generation_bank_settled_kWh'] == 50 and c['generation_bank_close_kWh'] == 0
    assert c['annual_surplus_payment_cad'] == D('5.00')
    z = electricity_bill(date(2017,5,1),date(2017,6,1),D(0),D(0))
    assert z['total_cad'] == D('6.49')
    # Existing dated gas model's public worked examples, zero-use basic charge.
    assert gas_bill(date(2017,1,1),[0]*30+[10])['total_cad'] == D('103.82')
    assert gas_bill(date(2017,1,1),[0]*31)['total_cad'] == D('12.71')
    return {'published_2015_net_meter_bill_CAD':'91.14',
            'generation_bank_deposit_withdrawal_settlement':True,
            'zero_use_electricity_minimum_CAD':'6.49',
            'gas_10_GJ_reference_CAD':'103.82','gas_zero_GJ_reference_CAD':'12.71'}


def generate(electricity_only=False):
    OUT.mkdir(parents=True,exist_ok=True)
    checks = check_reference_calculations()
    daily, electricity_path = electricity_daily()
    elec_rows = []
    bank = ZERO
    rates = residential_rates()
    for start,end in months():
        days = [start+timedelta(days=i) for i in range((end-start).days)]
        v = {k:sum(daily[d][k] for d in days) for k in next(iter(daily.values()))}
        row = electricity_bill(start,end,v['grid_import_kWh'],v['grid_export_kWh'],bank,
                               anniversary=start.month==12,rates=rates)
        row['gross_demand_kWh'] = v['gross_demand_kWh']
        row['pv_generation_kWh'] = v['pv_generation_kWh']
        assert row['generation_bank_close_kWh'] == bank + row['generation_bank_deposit_kWh'] - row['generation_bank_withdrawal_kWh'] - row['generation_bank_settled_kWh']
        bank = row['generation_bank_close_kWh']
        elec_rows.append(row)
    write_csv(OUT/'electricity-bills.csv',elec_rows)
    write_csv(OUT/'electricity-daily.csv',[{**prefix(d),'date_local':str(d),**v} for d,v in sorted(daily.items())])
    for y in range(2015,2018):
        year_rows = [r for r in elec_rows if r['service_start_local'].startswith(str(y))]
        assert year_rows[0]['generation_bank_open_kWh'] == ZERO
        assert year_rows[-1]['generation_bank_close_kWh'] == ZERO
        physical = sum(r['net_energy_kWh'] for r in year_rows)
        accounted = sum(r['billed_energy_kWh'] - r['generation_bank_settled_kWh'] for r in year_rows)
        assert abs(physical - accounted) < D('0.000000001')
        for r in year_rows:
            items = ['basic_cad','step1_energy_cad','step2_energy_cad','rate_rider_cad','gst_cad','pst_cad','clean_energy_levy_cad']
            assert r['total_cad'] == sum(r[k] for k in items)
    checks['all_36_electricity_bills_sum_exactly_to_rounded_line_items'] = True
    checks['all_3_electricity_years_reconcile_net_kWh_to_billed_kWh_minus_settled_kWh'] = True
    checks['all_1096_dates_have_exactly_one_effective_electricity_tariff'] = all(rate_for(d,rates) for d in daily)
    sources = {str(electricity_path.relative_to(ROOT)):digest(electricity_path),
               str((RATES/'west-hydro-residential-rates.csv').relative_to(ROOT)):digest(RATES/'west-hydro-residential-rates.csv'),
               'Article/cross-domain/h05_bills.py':digest(Path(__file__)),
               'Article/cross-domain/rates/billing-source-provenance.json':digest(RATES/'billing-source-provenance.json'),
               'Design/western_gas_model.py':digest(ROOT/'Design/western_gas_model.py'),
               'Design/western-gas-rates.csv':digest(ROOT/'Design/western-gas-rates.csv'),
               'Design/ccid-water-rates.csv':digest(ROOT/'Design/ccid-water-rates.csv')}
    gas_rows = []
    if not electricity_only:
        gas_path = OUT / 'gas-daily.csv'
        with gas_path.open() as f:
            source_gas = list(csv.DictReader(f))
        expected_days = [START+timedelta(days=i) for i in range((END-START).days)]
        if [date.fromisoformat(x['date_local']) for x in source_gas] != expected_days:
            raise ValueError('Gas daily source must contain all 1096 service days exactly once')
        for day,row in zip(expected_days,source_gas):
            if row['timestamp_utc'] != prefix(day)['timestamp_utc'] or datetime.fromisoformat(row['datetime_local']) != datetime.combine(day,time(),LOCAL):
                raise ValueError(f'Gas service-date clock mismatch on {day}')
        gas = {date.fromisoformat(x['date_local']):D(x['total_gas_GJ']) for x in source_gas}
        for start,end in months():
            values = [gas[start+timedelta(days=i)] for i in range((end-start).days)]
            bill = gas_bill(start,values)
            row = {**prefix(start),'home_id':HOME,'account_id':'WG-SYN-H05','utility':'gas','rate_schedule':'RS1',
                   'service_start_local':str(start),'service_end_exclusive_local':str(end),
                   'service_days':bill.pop('days'),'currency':'nominal CAD',
                   'consumption_GJ':bill.pop('consumption_gj')}
            for k,value in bill.items():
                row[k if k.endswith('_cad') else k+'_cad'] = value
            row['net_service_cost_cad'] = row['total_cad']
            row['billing_basis']='monthly service-period costs; final dated rates including 2015 true-up'
            row['rate_source_url']='Design/western-gas-rates.csv; per-row regulator sources'
            assert row['total_cad'] == sum(v for k,v in row.items() if k.endswith('_cad') and k not in ['total_cad','net_service_cost_cad'])
            gas_rows.append(row)
        write_csv(OUT/'gas-bills.csv',gas_rows)
        sources[str(gas_path.relative_to(ROOT))] = digest(gas_path)
    with (ROOT/'Design/ccid-water-rates.csv').open() as f:
        fee_rows = {int(r['year']):r for r in csv.DictReader(f)}
    water_rows = [{**prefix(date(y,1,1)),'home_id':HOME,'account_id':'CCID-SYN-H05','utility':'water','rate_schedule':'annual dwelling toll',
                   'service_start_local':f'{y}-01-01','service_end_exclusive_local':f'{y+1}-01-01',
                   'service_days':366 if calendar.isleap(y) else 365,'currency':'nominal CAD',
                   'annual_fee_cad':money(D(fee_rows[y]['annual_household_cad'])),
                   'volumetric_charge_cad':money(ZERO),'gst_cad':money(ZERO),'pst_cad':money(ZERO),
                   'total_cad':money(D(fee_rows[y]['annual_household_cad'])),
                   'net_service_cost_cad':money(D(fee_rows[y]['annual_household_cad'])),
                   'billing_basis':'flat annual unbottled-water toll; domestic+irrigation; excludes separate land tax',
                   'rate_source_url':'Design/ccid-water-rates.csv;2016-2017 scenario carry-forward'} for y in range(2015,2018)]
    write_csv(OUT/'water-bills.csv',water_rows)
    if not electricity_only:
        all_rows = sorted(elec_rows+gas_rows+water_rows,key=lambda r:(r['service_start_local'],r['utility']))
        write_csv(OUT/'utility-bills.csv',all_rows)
        annual=[]
        for y in range(2015,2018):
            selected=[r for r in all_rows if r['service_start_local'].startswith(str(y))]
            summary={**prefix(date(y,1,1)),'home_id':HOME,'service_year':y,'currency':'nominal CAD'}
            for utility in ['electricity','gas','water']:
                subset=[r for r in selected if r['utility']==utility]
                summary[utility+'_billed_cad']=sum(r['total_cad'] for r in subset)
            summary['electricity_surplus_payment_cad']=sum(r['annual_surplus_payment_cad'] for r in selected if r['utility']=='electricity')
            summary['net_utility_service_cost_cad']=sum(r['net_service_cost_cad'] for r in selected)
            annual.append(summary)
        write_csv(OUT/'utility-bills-annual.csv',annual)
        may=[r for r in all_rows if r['service_start_local']=='2017-05-01']
    else:
        may=[r for r in elec_rows if r['service_start_local']=='2017-05-01']
        annual=[]
    report={
        'home_id':HOME,'scope':'2015-2017 H05 worked-example scenario service-period costs',
        'clock':'fixed UTC-08:00; CSV timestamp prefixes identify service-period start, not invoice issue date',
        'electricity_months':len(elec_rows),'gas_months':len(gas_rows),'water_years':len(water_rows),
        'electricity_quarters':(END-START).days*96,'daily_rows':len(daily),
        'checks':checks,'may_2017':may,'annual':annual,'source_sha256':sources,
        'assumptions':[
            'Monthly calendar service periods; gas/electricity accounts continuously connected and paid on time.',
            'Electricity has zero opening generation bank at2015-01-01 and the twelfth monthly period closes each December.',
            'RS1289 banks net exported kWh between periods, offsets subsequent positive monthly net energy, and purchases remaining annual kWh atCAD0.0999/kWh. Physical exports are not all paid immediately.',
            'Annual generation purchase is recorded separately from charges as an accrued service-period payment; no cash receipt date is asserted. No GST collected by this unregistered household generator.',
            'Step1 threshold uses the published22.1918kWh/day equivalent of675kWh/month. Calendar-month boundaries coincide with all tariff changes, so no blended effective-date energy price is used.',
            'Electricity DARR is5% of rounded basic+block energy categories, GST5% on those charges plusDARR. Residential PST exemption; no ICE levy on electricity.',
            'Gas uses existing final effective-dated RS1 components with carbon,ICEandGST; no residential PST or franchise fee. This is service-date cost accounting, not the historical interim invoice/true-up cash sequence.',
            'Water toll covers unbottled domestic water and seasonal watering. CAD200/year excludes land tax and has no volumetric fee; 2016and2017 amounts are the approved2015 carry-forward scenario. No additional GST/PST is modelled for that exempt toll.',
            'Each charge category is rounded toCAD0.01 half-up before its bill total is formed. No connection, late-payment, deposit or infrastructure-capital charges.',
        ]
    }
    (OUT/'bill-validation.json').write_text(json.dumps(report,indent=2,default=str)+'\n')
    print(json.dumps({'electricity_months':len(elec_rows),'gas_months':len(gas_rows),'water_years':len(water_rows),'may_2017':may},indent=2,default=str))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--electricity-only',action='store_true',help='Create electricity/water while waiting for gas quantities')
    args=parser.parse_args()
    generate(args.electricity_only)
