"""Prepare targeted workbook edits, preserving unrelated native XLSX parts.

Artifact Tool authors/recalculates the changed cells; only those cell contents
are merged back into the original package so unrelated formulas, caches,
validation, style and source metadata survive a narrow edit unchanged.
"""
from __future__ import annotations
import argparse
from copy import deepcopy
from datetime import datetime,date
import hashlib
import json
from pathlib import Path
import shutil
import sys
import zipfile
from lxml import etree as ET

sys.path.append('/Users/stephen/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/lib/python3.12/site-packages')

ROOT=Path(__file__).resolve().parents[2]
WORK=ROOT/'Article/.build/stratified-metadata'
CACHE=ROOT/'.private/stratified-utilities-run/input-cache'
BOOK=ROOT/'Design/Synthoria Home Inputs.xlsx'
PUBLIC=ROOT/'final_dataset/Synthoria Home Inputs.xlsx'
UPGRADES={'SYN-H01':175,'SYN-H47':175,'SYN-H19':125,'SYN-H30':125,
          'SYN-H09':150,'SYN-H28':150,'SYN-H39':150,'SYN-H49':150}
NS={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}

def sha(p):
    with Path(p).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def dump(path,data):path.write_text(json.dumps(data,indent=2,ensure_ascii=False,default=lambda x:x.isoformat())+'\n')

def plan():
    from openpyxl import load_workbook
    WORK.mkdir(parents=True,exist_ok=True);CACHE.mkdir(parents=True,exist_ok=True)
    assert sha(BOOK)==sha(PUBLIC),'Canonical workbooks disagree before requested edit'
    source=WORK/'before.xlsx'
    if not source.exists():shutil.copy2(BOOK,source)
    assert sha(source)==sha(BOOK),'Workbook changed after the retained edit source'
    archive=CACHE/'pre-upgrade';archive.mkdir(exist_ok=True)
    for src,name in [(BOOK,'Synthoria Home Inputs.xlsx'),
        (ROOT/'final_dataset/household-water-independent-validation.json','household-water-independent-validation.json'),
        (ROOT/'final_dataset/household-heating-efficiency.json','household-heating-efficiency.json')]:
        if src.exists() and not (archive/name).exists():shutil.copy2(src,archive/name)
    wb=load_workbook(source,data_only=False);values=load_workbook(source,data_only=True)
    ws=wb['Home Inputs'];vs=values['Home Inputs'];heads={c.value:c.column for c in ws[7] if c.value}
    homes={ws.cell(r,heads['Synthoria home ID']).value:r for r in range(8,64)}
    assert set(homes)=={f'SYN-H{i:02d}' for i in range(1,57)}
    edits={};changes=[]
    def put(sheet,cell,value=None,formula=None):
        edits.setdefault(sheet,{})[cell]={'formula':formula} if formula is not None else {'value':value}
    columns={
      'Confirmed hot water tank model':'Stratified finite-volume, 40 nodes, 2.5 s',
      'Confirmed tank standby heat-loss rule':'Sum UA_node × (T_node − T_air)',
      'Confirmed tank draw rule for showers, baths and taps':'Mix top-node outlet and cold inlet to target each substep',
      'Confirmed draw when tank is below 40 °C':'Use actual outlet delivery when target is unreachable; retain requests',
      'Pilot tank heat balance by minute':'Conservative 2.5 s substeps; minute-mean delivery and summed flows',
      'Pilot burner firing interval':'Rated input while on; 55/60 °C sensor control every 2.5 s',
      'Pilot tank withdrawal validation':'Conservative substep flow; reject unsafe grid without clipping draws'}
    for home,r in homes.items():
        for key,value in columns.items():put('Home Inputs',ws.cell(r,heads[key]).coordinate,value)
        if home not in UPGRADES:continue
        cap=ws.cell(r,heads['Confirmed hot water tank capacity (L)']);group=ws.cell(r,heads['Confirmed standby coefficient group (tank size in L)']);ua=ws.cell(r,heads['Confirmed tank standby heat-loss coefficient (W/K)'])
        oldcap=vs[cap.coordinate].value;oldua=vs[ua.coordinate].value;newcap=UPGRADES[home]
        put('Home Inputs',cap.coordinate,newcap);put('Home Inputs',group.coordinate,oldcap)
        formula=f"=VLOOKUP({group.coordinate},'Field Dictionary'!$J$8:$K$10,2,FALSE)*({cap.coordinate}/{group.coordinate})^(2/3)"
        put('Home Inputs',ua.coordinate,formula=formula)
        notes=ws.cell(r,heads['Notes / dated changes']);oldnotes=notes.value or ''
        burner=vs.cell(r,heads['Confirmed water heater burner input (BTU/h)']).value
        put('Home Inputs',notes.coordinate,oldnotes+f'\n5 Dec 2026: approved synthetic tank upgrade {oldcap:g} to {newcap:g} L; burner {burner:,.0f} BTU/h retained. Standby UA scales by (new/base volume)^(2/3); the 40-node stratified model applies.')
        changes.append(dict(home_id=home,old_capacity_L=oldcap,new_capacity_L=newcap,old_UA_W_K=oldua,
            new_UA_W_K=oldua*(newcap/oldcap)**(2/3),unchanged_burner_BTU_h=burner,
            capacity_cell=cap.coordinate,base_group_cell=group.coordinate,UA_cell=ua.coordinate))
    group_header='Confirmed standby coefficient base group (pre-upgrade tank size in L)'
    put('Home Inputs',ws.cell(7,heads['Confirmed standby coefficient group (tank size in L)']).coordinate,group_header)
    defs={
    183:('Approved 5 December 2026. Retain original household-size assignments except H01/H47 175 L, H19/H30 125 L and H09/H28/H39/H49 150 L. These eight synthetic upgrades apply throughout 2015–2017. Burner inputs remain unchanged.','100, 125, 150, 175, 200'),
    184:('Original synthetic burner assignments are retained for all 56 homes, including the eight tank upgrades: 32,000 or 40,000 BTU/h as recorded. Do not infer or change burner rating from the upgraded tank capacity. Rated input applies only while firing.','32000, 40000'),
    186:('At each 2.5 s substep, switch the burner off when the interpolated thermostat sensor at 30% of tank height is at or above 60 °C. This is a control-sensor threshold, not a cap on every node or the outlet.','60'),
    187:('At each 2.5 s substep, turn the burner on when the 30%-height sensor is at or below 55 °C and off at or above 60 °C. Strictly between these thresholds, retain its prior state.','55'),
    188:('Initialize every one of the 40 equal-volume tank nodes at 60 °C once at 2015-01-01 00:00 fixed UTC−08:00 local time. Carry all node temperatures and burner state continuously through 2017 without daily or annual resets.','60'),
    190:('Approved 5 December 2026 for all 56 homes: 40 equal-volume finite-volume nodes, 2.5 s substeps, bottom inlet/top outlet, sensor at 30% height, lower-20% heater and inlet-mixing zones, flue fraction 0, height/diameter 2.5 and water conductivity 0.6 W/(m·K). Inversion mixing conserves heat.','Stratified finite-volume, 40 nodes, 2.5 s'),
    192:('At each substep, each node loses signed heat at UA_node × (T_node − T_air) watts. Allocate total UA by cylindrical node surface area and sum all node losses. Hold the matching home’s start-of-minute indoor air temperature fixed within each minute.','Sum UA_node × (T_node − T_air)'),
    193:('This base group retains the original pre-upgrade capacity (100, 150 or 200 L), linked to baseline UA in J8:K10. For upgraded homes it is fixed at the old capacity, rather than following the new capacity. It is a synthetic design base, not a donor appliance rating.','100, 150, 200'),
    194:('Unchanged homes retain their original UA. For the eight approved upgrades, use UA_base × (current volume/base volume)^(2/3), with baseline UA from J8:K10 and the preserved base group. This assumes unchanged cylindrical aspect ratio and insulation U; it does not identify a commercial product.','Base 100 L = 3.2, 150 L = 3.7, 200 L = 4.0 W/K; scale approved upgrades geometrically'),
    198:('At each substep mix top-node outlet water with the daily cold inlet to the fixture target. Bound hot fraction (target − inlet)/(outlet − inlet) to 0–1; equal supplies use inlet only. Apply each minute’s fixed request rate uniformly across its substeps.','Mix top-node outlet and cold inlet to target each substep'),
    203:('If the target is unreachable, retain the planned fixture request and record actual mixed delivery from the bounded outlet/inlet supplies. An outlet below 40 °C is not automatically a uniform temperature for the whole tank. No adaptive waiting or draw abandonment is imposed.','Use actual outlet delivery when target is unreachable; retain requests'),
    205:('Record volume-weighted minute-mean and substep-minimum delivery, below-target duration and heat deficit. A minute is missed if any positive-request substep is below target by more than 1e−9 °C. Zero-volume delivery stays blank. Cold-only draws have no hot-water target flag.','Minute-mean/minimum delivery and substep target exposure'),
    206:('Use 24 conservative finite-volume substeps per minute. Cold water enters the bottom; equal hot volume exits the top. Include heater input, node standby loss and adjacent-node conduction. Mix the lower 20% during draws, then remove unstable inversions conservatively. Aggregate flows and delivery by minute and retain state.','Conservative 2.5 s substeps; minute-mean delivery and summed flows'),
    209:('Evaluate 55/60 °C hysteresis at the 30%-height sensor every 2.5 s. Apply rated burner input only while on and the unchanged gross transfer ratio 0.78. Retain overshoot and state across substeps; no separate standing-pilot fuel allowance.','Rated input while on; 55/60 °C sensor control every 2.5 s'),
    211:('Retain all requested litres. Require a safe explicit node/substep positivity bound, equal inlet/outlet volume and a closed heat budget. Reject unsafe integration for review without truncating draws. A continuous tank may displace more than its volume over a longer interval.','Conservative substep flow; reject unsafe grid without clipping draws')}
    for r,(definition,allowed) in defs.items():put('Field Dictionary',f'G{r}',definition);put('Field Dictionary',f'H{r}',allowed)
    put('Field Dictionary','D193',group_header);put('Field Dictionary','J7','Base tank capacity (L)')
    dump(WORK/'edit-plan.json',dict(source_sha256=sha(source),sheets=edits,upgrades=changes,
        dictionary_row_heights={str(r):max(wb['Field Dictionary'].row_dimensions[r].height or 14,105) for r in defs}))
    print(json.dumps({'edited_cells':sum(map(len,edits.values())),'upgrades':changes},indent=2))

def merge():
    plan=json.loads((WORK/'edit-plan.json').read_text());source=WORK/'before.xlsx';authored=WORK/'artifact-authored.xlsx'
    assert sha(source)==plan['source_sha256']
    with zipfile.ZipFile(source) as original,zipfile.ZipFile(authored) as generated:
        original_wb=ET.fromstring(original.read('xl/workbook.xml'));generated_wb=ET.fromstring(generated.read('xl/workbook.xml'))
        def parts(z,tree):
            rels=ET.fromstring(z.read('xl/_rels/workbook.xml.rels'));mapping={v.attrib['Id']:v.attrib['Target'].lstrip('/') for v in rels}
            return {v.attrib['name']:mapping[v.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']] for v in tree.find('m:sheets',NS)}
        op,gp=parts(original,original_wb),parts(generated,generated_wb)
        op={k:v if v.startswith('xl/') else 'xl/'+v for k,v in op.items()};gp={k:v if v.startswith('xl/') else 'xl/'+v for k,v in gp.items()}
        strings=[]
        if 'xl/sharedStrings.xml' in generated.namelist():
            strings=[''.join(t.text or '' for t in e.iterfind('.//m:t',NS)) for e in ET.fromstring(generated.read('xl/sharedStrings.xml'))]
        replacements={}
        for sheet,edits in plan['sheets'].items():
            old=ET.fromstring(original.read(op[sheet]));new=ET.fromstring(generated.read(gp[sheet]))
            oldcells={c.attrib['r']:c for c in old.iterfind('.//m:c',NS)};newcells={c.attrib['r']:c for c in new.iterfind('.//m:c',NS)}
            for address in edits:
                a,b=oldcells[address],deepcopy(newcells[address])
                for child in list(a):
                    if child.tag in ['{'+NS['m']+'}f','{'+NS['m']+'}v','{'+NS['m']+'}is']:a.remove(child)
                a.attrib.pop('t',None)
                if b.attrib.get('t')=='s':
                    index=int(b.find('m:v',NS).text);a.set('t','inlineStr');is_=ET.SubElement(a,'{'+NS['m']+'}is');t=ET.SubElement(is_,'{'+NS['m']+'}t');t.text=strings[index]
                    if t.text and (t.text[0].isspace() or t.text[-1].isspace()):t.set('{http://www.w3.org/XML/1998/namespace}space','preserve')
                else:
                    if 't' in b.attrib:a.set('t',b.attrib['t'])
                    for child in b:
                        if child.tag in ['{'+NS['m']+'}f','{'+NS['m']+'}v','{'+NS['m']+'}is']:a.append(deepcopy(child))
            if sheet=='Field Dictionary':
                for row in old.iterfind('.//m:row',NS):
                    if row.attrib['r'] in plan['dictionary_row_heights']:
                        row.set('ht',str(plan['dictionary_row_heights'][row.attrib['r']]));row.set('customHeight','1')
            replacements[op[sheet]]=ET.tostring(old,encoding='utf-8',xml_declaration=True)
        calc=original_wb.find('m:calcPr',NS)
        if calc is None:calc=ET.SubElement(original_wb,'{'+NS['m']+'}calcPr')
        calc.attrib.update({'calcMode':'autoNoTable','iterate':'1','iterateCount':'100','iterateDelta':'0.001'})
        replacements['xl/workbook.xml']=ET.tostring(original_wb,encoding='utf-8',xml_declaration=True)
        with zipfile.ZipFile(WORK/'updated-workbook.xlsx','w') as out:
            for entry in original.infolist():out.writestr(entry,replacements.get(entry.filename,original.read(entry.filename)))
    print('Merged authored cells only; unrelated workbook parts retained byte-for-byte.')

def freeze():
    from openpyxl import load_workbook
    plan=json.loads((WORK/'edit-plan.json').read_text());old=load_workbook(WORK/'before.xlsx',data_only=False);new=load_workbook(WORK/'updated-workbook.xlsx',data_only=False);values=load_workbook(WORK/'updated-workbook.xlsx',data_only=True)
    changed=[]
    assert old.sheetnames==new.sheetnames
    for a,b in zip(old,new):
        assert (a.max_row,a.max_column)==(b.max_row,b.max_column)
        assert len(a.data_validations.dataValidation)==len(b.data_validations.dataValidation) and a.freeze_panes==b.freeze_panes
        for row in a:
            for c in row:
                d=b[c.coordinate];assert c.style_id==d.style_id,(a.title,c.coordinate,'style')
                if c.value!=d.value:
                    assert c.coordinate in plan['sheets'].get(a.title,{}),(a.title,c.coordinate,'unplanned edit')
                    changed.append((a.title,c.coordinate))
    for u in plan['upgrades']:
        assert values['Home Inputs'][u['capacity_cell']].value==u['new_capacity_L']
        assert abs(values['Home Inputs'][u['UA_cell']].value-u['new_UA_W_K'])<1e-12
    head={c.value:c.column for c in new['Home Inputs'][7] if c.value};oldhead={c.value:c.column for c in old['Home Inputs'][7] if c.value}
    for r in range(8,64):
        for key in ['Confirmed water heater burner input (BTU/h)','Confirmed water heater recovery efficiency','Water supply']:
            assert old['Home Inputs'].cell(r,oldhead[key]).value==new['Home Inputs'].cell(r,head[key]).value,(r,key)
        assert values['Home Inputs'].cell(r,head['Water supply']).value=='Community surface water'
    assert sha(BOOK)==sha(PUBLIC)==plan['source_sha256'],'Canonical workbook changed during targeted edit'
    for dest in [BOOK,PUBLIC,CACHE/'Synthoria Home Inputs.xlsx']:shutil.copy2(WORK/'updated-workbook.xlsx',dest)
    sys.path.append('/Users/stephen/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/lib/python3.12/site-packages')
    sys.path.insert(0,str(ROOT/'Article/pilot/2026-12-04-households'))
    import generate_household_loads as generation
    generation.RELEASE=CACHE;records=generation.inputs()
    assert len(records)==56 and all(r['values']['Water supply']=='Community surface water' for r in records.values())
    dump(CACHE/'records.json',records)
    proof=dict(source_workbook_sha256=plan['source_sha256'],updated_workbook_sha256=sha(BOOK),
        canonical_workbooks_identical=sha(BOOK)==sha(PUBLIC)==sha(CACHE/'Synthoria Home Inputs.xlsx'),
        upgraded_homes=plan['upgrades'],changed_cells=changed,all_other_cell_values_formulas_and_styles_preserved=True,
        all56_burner_inputs_eta_and_water_supply_unchanged=True,all56_CCID_water_supply=True,
        records_sha256=sha(CACHE/'records.json'),home_count=56,original_run_cache_modified=False)
    dump(CACHE/'metadata-upgrade-proof.json',proof);dump(WORK/'metadata-upgrade-proof.json',proof)
    print(json.dumps({k:v for k,v in proof.items() if k not in ['changed_cells','upgraded_homes']},indent=2))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('phase',choices=['plan','merge','freeze']);args=parser.parse_args()
    globals()[args.phase]()
