# SPDX-License-Identifier: AGPL-3.0-only
"""Follow House 05's first January shower to gas readings, its bill and parcel."""
from __future__ import annotations

import argparse
import csv
from datetime import date,datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import platform
import sys

HERE=Path(__file__).resolve().parent
NAMES=['home-placement.csv','household-utility-accounts.csv','household-gas-bills.csv',
       'township-map.geojson','house05-activity-log.csv','house05-gas.csv']


def sha(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();release=args.release.resolve();output=args.output.resolve()
    if output==release or output.is_relative_to(release):
        raise ValueError('Write example outputs outside the read-only release directory')
    if output.exists():raise FileExistsError('Use a new output directory: '+str(output))
    with (release/'release-inventory.csv').open(newline='') as f:inventory={r['FILENAME']:r for r in csv.DictReader(f)}
    for name in NAMES:assert (release/name).stat().st_size==int(inventory[name]['SIZE_BYTES']),name
    before={n:(release/n).stat().st_mtime_ns for n in NAMES}
    home='SYN-H05'
    def rows(name):
        with (release/name).open(encoding='utf-8',newline='') as f:yield from csv.DictReader(f)
    placement,=(r for r in rows('home-placement.csv') if r['HOME_ID']==home)
    account,=(r for r in rows('household-utility-accounts.csv') if r['HOME_ID']==home)
    bill,=(r for r in rows('household-gas-bills.csv') if r['HOME_ID']==home
        and r['ACCOUNT_ID']==account['GAS_ACCOUNT_ID'] and r['LOCAL_DATE']=='2015-01-01')
    start=int(bill['TIMESTAMP_UTC'])
    days=(date.fromisoformat(bill['PERIOD_END_EXCLUSIVE'])-date.fromisoformat(bill['LOCAL_DATE'])).days
    stop=start+days*86400
    assert days==int(bill['SERVICE_DAYS'])
    features=json.loads((release/'township-map.geojson').read_text())['features']
    point,=(f for f in features if f['properties'].get('home_id')==home and f['properties']['layer']=='home')
    parcel_id=placement['PARCEL_ID'];assert point['properties']['parcel_id']==parcel_id
    parcel,=(f for f in features if f['properties']['layer']=='residential_parcel' and f['properties']['id']==parcel_id)
    assert point['geometry']['type']=='Point' and parcel['geometry']['type']=='Polygon'
    event=next(r for r in rows('house05-activity-log.csv') if r['HOME_ID']==home
        and r['ACTIVITY']=='shower' and start<=int(r['TIMESTAMP_UTC'])<stop)
    event_start=int(event['TIMESTAMP_UTC'])
    event_end=datetime.fromisoformat(event['END_UTC_EXCLUSIVE'].replace('Z','+00:00')).timestamp()
    period_j=burner_j=minutes=0;overlapping=[]
    for r in rows('house05-gas.csv'):
        t=int(r['TIMESTAMP_UTC'])
        if t>=stop:break
        if t<start:continue
        assert t==start+minutes*60
        period_j+=int(r['TOTAL']);minutes+=1
        if t<event_end and t+60>event_start:
            burner_j+=int(r['HOT_WATER'])
            overlapping.append({'TIMESTAMP_UTC':t,'LOCAL_DATE':r['LOCAL_DATE'],'LOCAL_TIME':r['LOCAL_TIME'],
                'EVENT_ID':event['EVENT_ID'],'WHOLE_HOME_TOTAL_J':int(r['TOTAL']),
                'WHOLE_HOME_WATER_HEATER_BURNER_J':int(r['HOT_WATER']),
                'EVENT_OVERLAP_SECONDS':min(t+60,event_end)-max(t,event_start)})
    assert minutes==days*1440 and overlapping
    billed_j=int(bill['CONSUMPTION']);difference=period_j-billed_j
    rounding_bound=Decimal(minutes)/2+Decimal('0.5')
    assert abs(difference)<=rounding_bound
    # Golden values are reported in the approved README, independently of this extraction.
    assert (parcel_id,len(overlapping),burner_j,minutes,period_j,billed_j,difference,bill['TOTAL_BILLED'])==(
        'PJ-P05B',11,5275282,44640,17854383733,17854390535,-6802,'203.88')
    assert before=={n:(release/n).stat().st_mtime_ns for n in NAMES}
    summary={'home_id':home,'district':placement['DISTRICT'],'parcel_id':parcel_id,
        'home_point_coordinates':point['geometry']['coordinates'],'gas_account_id':account['GAS_ACCOUNT_ID'],
        'event_id':event['EVENT_ID'],'event_start_utc':event['TIMESTAMP_UTC'],
        'event_end_utc_exclusive':event['END_UTC_EXCLUSIVE'],'overlapping_meter_minutes':len(overlapping),
        'whole_home_water_heater_burner_input_during_overlapping_minutes_J':burner_j,
        'service_period_start_utc':start,'service_period_end_utc_exclusive':stop,'service_days':days,
        'meter_minutes':minutes,'published_meter_total_J':period_j,'billed_consumption_J':billed_j,
        'meter_minus_bill_J':difference,'whole_joule_rounding_allowance_including_bill_J':str(rounding_bound),
        'gas_bill_nominal_CAD':bill['TOTAL_BILLED'],
        'interpretation':'The burner total is whole-home fuel during overlapping meter minutes, not fuel attributable exactly to the shower. Storage, delayed recovery, concurrent draws and partial-minute overlap prevent that attribution. Event and service-period ends are exclusive.'}
    output.mkdir(parents=True)
    table=output/'overlapping-minutes.csv'
    with table.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(overlapping[0]),lineterminator='\n');writer.writeheader();writer.writerows(overlapping)
    result=output/'result.json';result.write_text(json.dumps(summary,indent=2)+'\n')
    report={'status':'passed','all_checks_pass':True,'release':str(release),
        'scope':'One first shower and its overlapping gas minutes; all January 2015 gas meter minutes; household/account/parcel joins. No household generation is rerun.',
        'script_sha256':sha(Path(__file__)),'source_provenance_sha256':sha(HERE/'source-provenance.json'),
        'release_inventory_sha256':sha(release/'release-inventory.csv'),
        'input_identity':{n:{'bytes':(release/n).stat().st_size,'sha256_from_release_inventory':inventory[n]['SHA256']} for n in NAMES},
        'input_identity_scope':'Expected input hashes are recorded from the release inventory; large files are not rehashed. The stated rows, arithmetic and joins are checked directly.',
        'input_modification_times_unchanged':True,'checks':{'household_account_and_parcel_unique':True,
            'home_point_and_parcel_polygon_found':True,'exclusive_event_and_service_ends':True,
            'consecutive_service_minutes':minutes,'overlapping_meter_minutes':len(overlapping),
            'meter_bill_difference_within_rounding_bound':True,'approved_README_golden_values_match':True},
        'outputs':{p.name:sha(p) for p in (table,result)},
        'runtime':{'python':platform.python_version(),'executable':sys.executable,'dependencies':'Python standard library only'}}
    (output/'validation.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'status':'passed','home':home,'overlapping_minutes':len(overlapping),
        'burner_input_J':burner_j,'meter_minus_bill_J':difference,'output':str(output)}))


if __name__=='__main__':main()
