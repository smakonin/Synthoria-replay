from pathlib import Path
from io import BytesIO
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
import json,hashlib,re,datetime

ROOT=Path(__file__).resolve().parents[3]
p=ROOT/'Design/Synthoria Home Inputs.xlsx'
b=p.read_bytes();w=load_workbook(BytesIO(b),read_only=True,data_only=True)
out=Path(__file__).resolve().parent
ids=['SYN-H03','SYN-H05','SYN-H06','SYN-H31','SYN-H33','SYN-H34']
def scalar(x):return x.isoformat() if isinstance(x,(datetime.date,datetime.time)) else x
def records(sheet,headerrow):
    rows=list(w[sheet].iter_rows(values_only=True));headers=rows[headerrow-1]
    return [dict(row_number=i+1,values={k:scalar(v) for k,v in zip(headers,row) if k is not None})
            for i,row in enumerate(rows[headerrow:],headerrow)]
home={r['values'].get('Synthoria home ID'):r for r in records('Home Inputs',7)
      if r['values'].get('Synthoria home ID') in ids}
adult=records('Adult Occupations',12);school=records('School Occupancy',11)
for hid,r in home.items():
    r['adult_records']=[x for x in adult if x['values'].get('Home ID')==hid]
    r['school_record']=next((x for x in school if x['values'].get('Synthoria home ID')==hid),None)
    r['cell_references']={str(k):'Home Inputs!'+get_column_letter(i+1)+str(r['row_number'])
        for i,k in enumerate(list(w['Home Inputs'].iter_rows(values_only=True))[6]) if k}
    v=r['values'];H={'Basic':1.8,'Standard':1.2,'Upgraded':.8}[v['Insulation / envelope']]*v['Floor area (m²)']
    heaters=[v['Primary heating'],v['Backup heating']]
    gas=any('Natural gas' in x for x in heaters)
    dual='Heat pump' in heaters and gas
    r['derived_confirmed_ratings']={
        'heat_loss_w_per_k':H,'thermal_capacity_kj_per_k':250*v['Floor area (m²)'],
        'design_heating_output_kw':H*48/1000,'gas_unit_output_kw':H*48/1000 if gas else 0,
        'heat_pump_output_kw':H*(26 if dual else 48)/1000 if 'Heat pump' in heaters else 0,
        'dual_fuel_changeover_c':-2 if dual else None,
        'electric_baseboard_kw':H*48/1000 if v['Primary heating']=='Electric baseboard' else 0,
        'wholehome_cooling_output_kw':H*12/1000 if v['Cooling'] in ['Heat pump cooling','Fixed AC'] else 0,
        'gas_auxiliary_w':50 if any('boiler' in x for x in heaters) else 300 if any('furnace' in x for x in heaters) else 0}
calendar=[x for x in records('School Calendar',11)
    if isinstance(x['values'].get('First date'),str) and re.match(r'^201[567]-',x['values']['First date'])]
result={
    'source':{'path':str(p),'sha256':hashlib.sha256(b).hexdigest(),'frozen_values_only':True},
    'selected_home_ids':ids,
    'clock':'fixed UTC-08:00; absence intervals half-open; residents home outside listed times',
    'homes':home,'school_calendar':calendar,'field_dictionary':records('Field Dictionary',7),
    'missing_or_unassigned':[
        'Specific fridge/freezer/washer/dryer/dishwasher ratings or per-house appliance-cycle frequencies',
        'Lights/computer/TV device counts and per-device wattages',
        'DHW storage vs tankless design, gas burner input capacity/efficiency',
        'PV inverter efficiency/shading model','EV daily travel/required charging energy profile',
        'Window-ventilation effective conductance when open (trigger confirmed, exchange increment unassigned)'],
    'available_files':{'occupancy':'final_dataset/household-occupancy-minute.csv',
        'initial_indoor_temperature':'final_dataset/household-indoor-temperature-minute.csv'},
    'child_identity_note':'Child IDs not assigned in workbook; pilot uses stable C01.. labels with school-age first then preschool for selected households, without claiming approved person-level roster identities'}
(out/'inputs-audit-households.json').write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n')
print(result['source'],len(calendar),[(h,len(home[h]['adult_records'])) for h in ids])
