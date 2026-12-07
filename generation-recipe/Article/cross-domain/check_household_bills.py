"""Recompute published bill rows from source rates/usage, without bill helpers."""
from pathlib import Path
from decimal import Decimal,ROUND_HALF_UP
from datetime import date,timedelta
import csv,json,sys
ROOT=Path(__file__).resolve().parents[2]
D=Decimal
M=lambda v:v.quantize(D('.01'),rounding=ROUND_HALF_UP)

def read(path):
 with path.open() as f:return list(csv.DictReader(f))

def audit(output,gas_dirs):
 output=Path(output);gas_dirs=Path(gas_dirs)
 rates=read(ROOT/'Article/cross-domain/rates/west-hydro-residential-rates.csv')
 gasrates=[r for r in read(ROOT/'Design/western-gas-rates.csv') if r['rate_schedule']=='RS1']
 electricity=read(output/'electricity-bills.csv');gas=read(output/'gas-bills.csv');water=read(output/'water-bills.csv')
 banks={};ecount=0;gcount=0
 for r in electricity:
  start=date.fromisoformat(r['service_start_local']);end=date.fromisoformat(r['service_end_exclusive_local']);days=(end-start).days
  rate=next(q for q in rates if q['effective_from']<=str(start)<q['effective_until_exclusive'])
  opening=banks.get(r['home_id'],D(0));imp=D(r['grid_import_kWh']);exp=D(r['grid_export_kWh']);net=imp-exp
  added=max(-net,D(0));used=min(max(net,D(0)),opening);billed=max(net-used,D(0));bank=opening+added-used
  settled=bank if start.month==12 else D(0);bank-=settled;banks[r['home_id']]=bank
  for k,v in [('net_energy_kWh',net),('generation_bank_open_kWh',opening),('generation_bank_deposit_kWh',added),('generation_bank_withdrawal_kWh',used),('generation_bank_settled_kWh',settled),('generation_bank_close_kWh',bank),('billed_energy_kWh',billed)]:assert D(r[k])==v,(r['home_id'],start,k)
  threshold=D(rate['step1_kwh_per_day'])*days;low=min(billed,threshold);high=billed-low
  costs={'basic_cad':M(D(rate['basic_cad_per_day'])*days),'step1_energy_cad':M(low*D(rate['step1_cad_per_kwh'])),'step2_energy_cad':M(high*D(rate['step2_cad_per_kwh']))}
  purchase=sum(costs.values());costs['rate_rider_cad']=M(purchase*D('.05'));costs['gst_cad']=M((purchase+costs['rate_rider_cad'])*D('.05'));costs['pst_cad']=D(0);costs['clean_energy_levy_cad']=D(0)
  for k,v in costs.items():assert D(r[k])==v,(r['home_id'],start,k)
  assert D(r['total_cad'])==sum(costs.values());assert D(r['annual_surplus_payment_cad'])==M(settled*D('.0999'));ecount+=1
 current=None;daily=None
 for r in gas:
  home=r['home_id']
  if home!=current:
   options=[gas_dirs/home,gas_dirs/home.replace('SYN-H','H'),gas_dirs]
   folder=next(p for p in options if (p/'gas-daily.csv').exists())
   daily={q['date_local']:D(q['total_gas_GJ']) for q in read(folder/'gas-daily.csv')};current=home
  start=date.fromisoformat(r['service_start_local']);end=date.fromisoformat(r['service_end_exclusive_local']);n=(end-start).days
  raw={k:D(0) for k in ['basic_cad','delivery_with_riders_cad','storage_transport_with_rider_cad','commodity_cad']};quantity=D(0)
  for offset in range(n):
   day=start+timedelta(days=offset);q=daily[str(day)];rate=next(v for v in gasrates if v['effective_from']<=str(day)<v['effective_until_exclusive'])
   quantity+=q;raw['basic_cad']+=D(rate['basic_cad_per_day'])
   raw['delivery_with_riders_cad']+=q*sum(D(rate[k]) for k in ['delivery_base_cad_per_gj','rider_2_phase_in_cad_per_gj','rider_3_earnings_sharing_cad_per_gj','rider_4_rsda_cad_per_gj','rider_5_rsam_cad_per_gj'])
   raw['storage_transport_with_rider_cad']+=q*(D(rate['storage_transport_base_cad_per_gj'])+D(rate['rider_6_mcra_cad_per_gj']));raw['commodity_cad']+=q*D(rate['commodity_cad_per_gj'])
  costs={k:M(v) for k,v in raw.items()};purchase=sum(costs.values());costs.update(carbon_tax_cad=M(quantity*D('1.4898')),clean_energy_levy_cad=M(purchase*D('.004')),pst_cad=D(0));costs['gst_cad']=M((purchase+costs['carbon_tax_cad'])*D('.05'))
  assert D(r['consumption_GJ'])==quantity
  for k,v in costs.items():assert D(r[k])==v,(home,start,k)
  assert D(r['total_cad'])==sum(costs.values());gcount+=1
 accounts={r['home_id']:r for r in read(output/'utility-accounts.csv')}
 for r in water:
  connected=accounts[r['home_id']]['ccid_fee_applies']=='True';assert D(r['total_cad'])==(D(200) if connected else D(0))
 connected_count=sum(r['ccid_fee_applies']=='True' for r in accounts.values())
 for year in [2015,2016,2017]:assert sum(D(r['total_cad']) for r in water if r['service_start_local']==f'{year}-01-01')==D(200)*connected_count
 annual=read(output/'utility-bills-annual.csv')
 for r in annual:
  subset=lambda rr:[q for q in rr if q['home_id']==r['home_id'] and q['service_start_local'].startswith(r['service_year'])]
  e,g,w=map(subset,[electricity,gas,water]);total=sum(D(q['total_cad']) for q in e+g+w)-sum(D(q['annual_surplus_payment_cad']) for q in e)
  assert D(r['net_utility_service_cost_cad'])==total
 proof={'electricity_bills_independently_recomputed':ecount,'gas_bills_independently_recomputed':gcount,'water_fee_rows_checked':len(water),'annual_rows_reconciled':len(annual),'all_line_items_and_credit_banks_match':True,'CCID_annual_total_CAD':200*connected_count,'method':'Direct arithmetic from dated rate CSVs and exported usage, without importing either billing implementation.'}
 (output/'independent-billing-checks.json').write_text(json.dumps(proof,indent=2)+'\n');print(json.dumps(proof))

if __name__=='__main__':audit(sys.argv[1],sys.argv[2])
