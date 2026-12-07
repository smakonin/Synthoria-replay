"""Refresh current household pair values without rewriting electrical provenance."""
from collections import Counter
from pathlib import Path
import csv
import hashlib
import json
import shutil
import sys

ROOT=Path(__file__).resolve().parents[2]
OUT=ROOT/'final_dataset/scenario-inputs'
CACHE=ROOT/'.private/stratified-utilities-run/input-cache'
ARCHIVE=ROOT/'.private/stratified-utilities-run/pre-upgrade-derived-metadata/scenario-inputs'

def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def read(path):
    with path.open(newline='') as f:return list(csv.DictReader(f))

def main():
    ARCHIVE.mkdir(parents=True,exist_ok=True)
    for name in ['donor-pair-fields.csv','home-run-configurations.csv','validation.json']:
        if not (ARCHIVE/name).exists():shutil.copy2(OUT/name,ARCHIVE/name)
    old=read(ARCHIVE/'donor-pair-fields.csv');receipt=json.loads((OUT/'validation.json').read_text())
    original_sources=receipt['source_sha256'].copy()
    before_config=sha(OUT/'home-run-configurations.csv')
    sys.path.insert(0,str(ROOT/'Design'))
    import export_scenario_inputs as exporter
    exporter.pairs(CACHE/'records.json')
    new=read(OUT/'donor-pair-fields.csv')
    key=lambda r:(r['baseline_home_id'],r['variant_home_id'],r['group'],r['field'])
    preserved=lambda r:r['group']!='home' and not (r['group']=='placement' and r['field'] in ['water_provider','water_intake_id'])
    assert {key(r):r for r in old if preserved(r)}=={key(r):r for r in new if preserved(r)},'Unrelated non-household source metadata changed'
    assert sha(OUT/'home-run-configurations.csv')==before_config,'Electrical configuration changed'
    assert len({(r['baseline_home_id'],r['variant_home_id']) for r in new})==28
    record=json.loads((CACHE/'records.json').read_text())
    for r in new:
        if r['group']!='home':continue
        a=record[r['baseline_home_id']]['values'];b=record[r['variant_home_id']]['values'];f=r['field']
        assert json.loads(r['baseline_json'])==a[f] and json.loads(r['variant_json'])==b[f]
    file='donor-pair-fields.csv'
    details={'scope':'Current synthetic household values after approved tank/model and56-CCID updates; original electrical/weather generation sources remain unchanged.',
        'file':file,'file_sha256':sha(OUT/file),'rows':len(new),
        'current_household_sources_sha256':{str(p.relative_to(ROOT)):sha(p) for p in [CACHE/'records.json',CACHE/'Synthoria Home Inputs.xlsx',ROOT/'final_dataset/Synthoria Home Placement.csv']},
        'previous_file_sha256':sha(ARCHIVE/file),'previous_receipt_sha256':sha(ARCHIVE/'validation.json'),
        'electrical_configuration_file_unchanged':True,'unrelated_non_household_pair_fields_unchanged':True,
        'updated_current_water_placement_fields':['water_provider','water_intake_id'],
        'exporter_sha256':sha(ROOT/'Design/export_scenario_inputs.py'),'refresh_script_sha256':sha(Path(__file__))}
    (OUT/'current-household-metadata.json').write_text(json.dumps(details,indent=2)+'\n')
    receipt['files'][file]={'sha256':details['file_sha256'],'rows':len(new)}
    receipt['pair_field_counts']=dict(Counter(r['comparison'] for r in new))
    receipt.setdefault('file_source_overrides',{})[file]={'receipt':'current-household-metadata.json',
        'receipt_sha256':sha(OUT/'current-household-metadata.json'),
        'scope':details['scope'],'current_household_sources_sha256':details['current_household_sources_sha256']}
    assert receipt['source_sha256']==original_sources
    (OUT/'validation.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print(json.dumps(details,indent=2))

if __name__=='__main__':main()
