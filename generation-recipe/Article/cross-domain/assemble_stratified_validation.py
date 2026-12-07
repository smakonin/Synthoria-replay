"""Bind the new independently checked stratified release artifacts together."""
from pathlib import Path
import csv
import hashlib
import json

ROOT=Path(__file__).resolve().parents[2]
RUN=ROOT/'.private/stratified-utilities-run'
FINAL=RUN/'release-staging'
HOMES=[f'SYN-H{i:02d}' for i in range(1,57)]


def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def main():
    names={'water':'household-water-independent-validation.json',
      'gas':'household-gas-independent-validation.json',
      'delivery':'household-water-delivery-target-summary.json',
      'csv':'household-utilities-csv-readback.json',
      'bills':'household-utility-bills/independent-billing-checks.json',
      'billing_generation':'household-utility-bills/billing-validation.json',
      'generation':'household-utilities-generation.json'}
    p={key:json.loads((FINAL/name).read_text()) for key,name in names.items()}
    assert p['water']['all_pass'] and p['water']['home_ids']==HOMES
    assert p['gas']['all_checks_pass'] and p['gas']['home_ids']==HOMES
    assert p['gas']['household_minutes']==88381440
    assert p['delivery']['all_homes_pass_selected_shower_service']
    assert p['delivery']['home_ids']==HOMES
    assert p['csv']['all_minute_and_daily_checks_pass'] and p['csv']['wide_files']==7
    assert p['csv']['checkpoint_rows']==61432
    bills=p['bills']
    assert bills['all_line_items_and_credit_banks_match']
    for key,count in [('electricity_bills_independently_recomputed',2016),('gas_bills_independently_recomputed',2016),('water_fee_rows_checked',168),('annual_rows_reconciled',168)]:
        assert bills[key]==count,(key,bills[key])
    billing=p['billing_generation']['checks']
    assert billing['H05_all_39_electricity_and_water_bill_rows_identical']
    assert billing['H05_gas_recomputed_from_approved_stratified_daily_fuel']
    assignment=FINAL/'household-heating-efficiency.json'
    assert sha(assignment)==p['generation']['assignment_sha256']==sha(RUN/'input-cache/heating-efficiency-assignments.json')
    assert p['gas']['frozen_records_sha256']==sha(RUN/'input-cache/records.json')
    for home in p['gas']['homes']:
        receipt=json.loads((RUN/'homes'/home['home_id']/'run-complete.json').read_text())
        assert receipt['fingerprint']['assignments']==sha(assignment)
        assert receipt['gas_npz_sha256']==home['source_sha256']['gas_results']
    for item in p['csv']['files']:
        assert sha(FINAL/item['path'])==item['sha256']
    for key in ['domestic_water_L','tank_draw_L']:
        equivalent='tank_withdrawal_L' if key=='tank_draw_L' else key
        assert abs(p['generation']['totals'][key]-p['gas']['totals'][equivalent])<1e-5
    csv_paths={FINAL/item['path'] for item in p['csv']['files']}
    csv_paths.update(FINAL/name for name in ['household-utilities-daily.csv','household-heating-efficiency.csv',
      'household-water-heater-exceptions.csv','household-water-heater-node-checkpoints.csv'])
    for directory in ['household-utility-events','household-utility-bills']:
        csv_paths.update((FINAL/directory).glob('*.csv'))
    for path in sorted(csv_paths):
        with path.open(newline='') as f:header=next(csv.reader(f))
        assert header[:2]==['timestamp_utc','datetime_local'],str(path)
    with (FINAL/'household-heating-efficiency.csv').open() as f:assignments=list(csv.DictReader(f))
    assert len(assignments)==132 and sorted({r['home_id'] for r in assignments})==HOMES
    report={'all_completed_utility_checks_pass':True,
      'scope':'56 residential homes; approved eight tank upgrades and central40-node stratified model;2015–2017',
      'home_ids':HOMES,'minute_intervals_per_home':1578240,'home_minute_intervals_per_quantity':88381440,
      'wide_csv_files':7,'daily_home_rows':61376,'itemized_service_period_bills':4200,
      'annual_household_summaries':168,'heating_assignment_rows':len(assignments),
      'node_checkpoint_rows_including_final_endpoint':61432,'CSV_prefix_files_checked':len(csv_paths),
      'H05_reference_parity':{'electricity_and_water_bill_rows':True,'legacy_DHW_gas_and_gas_bills':False,
        'explanation':'Space/cooking inputs and fixture requests remain unchanged. The approved stratified DHW model changes tank withdrawals, DHW fuel and gas bills.'},
      'delivery_targets':{k:v for k,v in p['delivery'].items() if k!='homes'},
      'gas_summary':{'all_checks_pass':True,'home_count':56,
        'independent_replayed_complete_days':p['gas']['independent_replayed_complete_days'],
        'totals':p['gas']['totals']},
      'totals':p['generation']['totals'],
      'evidence':{key:{'path':name,'sha256':sha(FINAL/name)} for key,name in names.items()},
      'assignment_sha256':sha(assignment),'assembler_sha256':sha(Path(__file__)),
      'limits':p['gas']['limits']+[
        'Finite storage shortfalls remain reported; service targets are explicit project design preferences.',
        'These checks establish internal implementation/accounting/export consistency, not independently measured population realism or full archival completion.',
        'The archived mixed and stratified pilot cases remain distinct historical analyses; their flag definitions differ from production any-substep flags.']}
    (FINAL/'household-utilities-validation.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:v for k,v in report.items() if isinstance(v,(bool,int))},indent=2))


if __name__=='__main__':main()
