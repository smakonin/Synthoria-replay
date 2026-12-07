"""Update only H05's worked-example prose in the current shared paper source."""
from pathlib import Path
import csv
import json

ROOT=Path(__file__).resolve().parents[2]


def main():
    data=ROOT/'Article/.build/outline-content.json'
    summary=json.loads((ROOT/'Article/figures/h05-cross-domain-data/completion-summary.json').read_text())
    with (ROOT/'.private/stratified-utilities-run/release-staging/household-utility-bills/utility-bills-annual.csv').open() as f:
        annual=next(r for r in csv.DictReader(f) if r['home_id']=='SYN-H05' and r['service_year']=='2017')
    original=data.read_bytes();paper=json.loads(original)
    matches=[s for sec in paper['sections'] for s in sec.get('subsections',[]) if s.get('heading')=='A linked household example']
    assert len(matches)==1
    sub=matches[0];w=summary['water_L'];g=summary['gas_GJ'];b=summary['bills']
    sub['paragraphs'][1]=(
      f"On 24 May 2017, domestic water totals {w['domestic_L']:,.3f} L and irrigation {w['irrigation_L']:,.0f} L, giving {w['total_L']:,.3f} L at the household supply boundary. "
      f"The tank supplies {w['tank_draw_L']:,.3f} L of the domestic total; these litres are not added again. "
      f"Gas fuel totals {g['total_gas_GJ']:.6f} GJ, comprising space heating {g['boiler_gas_GJ']:.6f} GJ, water heating {g['dhw_gas_GJ']:.6f} GJ and cooking {g['cooking_gas_GJ']:.6f} GJ. "
      "H05 uses the production 40-node stratified tank with its retained 150 L storage and 40,000 BTU/h burner input. Water-heater recovery can follow an earlier draw because the tank carries energy between minutes.")
    sub['paragraphs'][2]=(
      f"The cost panel uses complete service periods. May 2017 electricity costs CAD{b['electricity']['total_CAD']}, gas costs CAD{b['gas']['total_CAD']} for {float(b['gas']['source_row']['consumption_GJ']):.6f} GJ, and water costs CAD200 for the entire 2017 year. "
      f"May electricity exports increase the generation bank to {float(b['electricity']['source_row']['generation_bank_close_kWh']):.3f} kWh; they are not a cash payout that month. "
      f"Annual 2017 net costs across the three services are CAD{float(annual['net_utility_service_cost_cad']):,.2f} after the separately recorded electricity surplus purchase. "
      "These values describe the stated H05 scenario and account settings, not observed expenditure or regional affordability.")
    caption=sub['caption']
    caption=caption.replace('Full 2015–2017 state histories support this day; the 0.85 HHV boiler conversion is an assigned synthetic parameter.',
      'Full 2015–2017 state histories support this day. Water heating uses the 40-node stratified model with 150 L storage and a 40,000 BTU/h burner; the 0.85 HHV space-heating boiler conversion is a separate assigned synthetic parameter.')
    sub['caption']=caption
    for sec in paper['sections']:
        for plate in sec.get('atlas_figures',[]):
            if plate.get('file')=='../final_dataset/synthoria-home-floor-plans.pdf' and plate.get('page')==5:
                old='Dimensions and equipment positions are model assumptions.'
                if 'The hot-water legend records' not in plate['caption']:
                    plate['caption']=plate['caption'].replace(old,'The hot-water legend records 150 L storage and 40,000 BTU/h burner input. '+old)
    assert data.read_bytes()==original,'Shared paper source changed during targeted edit; retry from current file'
    temporary=data.with_name('.outline-content-h05-stratified.json')
    temporary.write_text(json.dumps(paper,indent=2,ensure_ascii=False)+'\n');temporary.replace(data)
    print('Updated H05 usage numbers and current tank caption from independently audited generation/bills.')


if __name__=='__main__':main()
