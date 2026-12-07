"""Export DS02/10/10.1 from the frozen utility inputs and production event ledgers."""
import csv
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / 'final_dataset'
INPUT = ROOT / '.private/township-utilities-run/input-cache'
N = 1096 * 1440
LOCAL = timezone(timedelta(hours=-8))
START = datetime(2015, 1, 1, tzinfo=LOCAL)
DAYS = [date(2015, 1, 1) + timedelta(days=i) for i in range(1096)]
sys.path.insert(0, str(ROOT / 'Article/pilot/2026-12-04-households'))
from production_activity import resident_days
from routines import day_class, _absence

FIELDS = ['timestamp_utc','datetime_local','end_utc_exclusive','end_local_exclusive','home_id',
          'event_id','activity','resident_ids','location','origin','source','source_key','parent_activity_id']
CLOCK = ['2015-01-01T08:00:00Z','2015-01-01 00:00:00-08:00']
OCC = ['adult-occupancy-minute.csv','child-occupancy-minute.csv']


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


@lru_cache(maxsize=65536)
def labels(minute):
    local = START + timedelta(minutes=float(minute))
    return (local.astimezone(timezone.utc).isoformat().replace('+00:00','Z'), local.isoformat(sep=' '))


def spans(mask):
    edges = np.flatnonzero(np.diff(mask.astype(np.int8), prepend=0, append=0))
    return zip(edges[::2], edges[1::2])


def home_export(args):
    hid, record, folder = args
    home = record['values']
    people, present, _, work, _ = resident_days(record, DAYS, 20261204)
    ids = [p['id'] for p in people]
    adults = np.array([p['group']=='adult' for p in people])
    counts = np.array([present[adults].sum(axis=0),present[~adults].sum(axis=0)],dtype='uint8')
    np.save(folder/(hid+'.npy'),counts)
    rows = []
    def add(a,b,eid,activity,members,location,origin,source,key,parent=''):
        if b<=0 or a>=N:
            return
        a,b=max(a,0),min(b,N)
        assert a<b and set(members)<=set(ids), (hid,eid,a,b,members)
        rows.append((a, [*labels(a),*labels(b),hid,eid,activity,'|'.join(members),location,origin,source,key,parent]))

    for j,p in enumerate(people):
        person=p['id']
        for flag,place in [(True,'home'),(False,'away')]:
            for a,b in spans(present[j]==flag):
                add(a,b,f'{person}-presence-{a}','presence',[person],place,'inferred','resident_days',person)
        for a,b in spans(work[j]):
            add(a,b,f'{person}-work-{a}','scheduled paid work',[person],p['row']['Usual workplace'],
                'inferred','paid work schedule',person)
        if p['group']!='adult':
            for i,day in enumerate(DAYS):
                if day_class(day) not in ('weekday','early'):
                    continue
                for start,end in _absence(record,p,day):
                    lo=i*1440+start
                    for u,v in spans(~present[j,lo:i*1440+end]):
                        a=lo+u
                        add(a,lo+v,f'{person}-school-routine-{a}',
                            'school-day absence' if p['group']=='school_age' else 'preschool-day absence',
                            [person],'away','inferred','school calendar and usual absence',person)

    raw=ROOT/'.private/native-household-run'/hid[-3:]/hid
    def entries(name):
        return enumerate(json.loads((raw/(name+'.json')).read_text()))
    for i,e in entries('meals'):
        a,b=e['start'],e['end']
        eid=f"{hid}-meal-{e['kind']}-{a}"
        add(a,b,eid,e['kind']+' preparation',[ids[e['cook']]],'home','recorded','meals.json',i)
        add(b,b+5,eid+'-sit',e['kind']+' sit-down',[ids[k] for k in e['residents']],
            'home','inferred','meals.json',i,eid)
    for i,e in entries('appliances'):
        if e['status']=='placed':
            a=e['start_s']/60
            add(a,a+e['reference_wave_seconds']/60,e['event_id'],e['channel']+' cycle',[],
                'home','recorded','appliances.json',i)
    for i,e in entries('trips'):
        add(e['start'],e['end'],f'{hid}-trip-{i}',e['kind']+' trip window',
            [home['Primary EV driver (resident ID)']],'away','recorded','trips.json',i)
    for i,e in entries('charging'):
        if e['end']==e['start']:
            assert e['meter_kwh']==0
            continue
        add(e['start'],e['end'],f'{hid}-charge-{i}','EV charging',[],'home','recorded','charging.json',i)
    source=f'{hid}-water-events.csv'
    with (RELEASE/'household-utility-events'/source).open() as f:
        for e in csv.DictReader(f):
            a,b=map(float,(e['start_minute_from_origin'],e['end_exclusive_minute_from_origin']))
            add(a,b,e['event_id'],e['fixture'],[p for p in (e['person_id'],e['supervisor_id']) if p],
                e['location'],'recorded',source,e['event_id'],e['activity_id'])
    keys={row[5] for _,row in rows}
    assert len(keys)==len(rows),hid
    assert all(not row[-1] or row[-1] in keys for _,row in rows),hid
    with (RELEASE/'household-utility-events'/f'{hid}-gas-events.csv').open() as f:
        assert all(not e['activity_id'] or e['activity_id'] in keys for e in csv.DictReader(f))
    path=folder/'activity-logs'/(hid+'.csv')
    with path.open('w',newline='') as f:
        writer=csv.writer(f,lineterminator='\n')
        writer.writerow(FIELDS)
        writer.writerows(row for _,row in sorted(rows,key=lambda item:(item[0],item[1][5])))
    # Replay the exported presence intervals by resident, including the final boundary.
    cursor=dict.fromkeys(ids,0)
    reconstructed=np.zeros_like(counts)
    with path.open(newline='') as f:
        for e in csv.DictReader(f):
            if e['activity']!='presence':
                continue
            person=e['resident_ids']
            a,b=[int((datetime.fromisoformat(e[k].replace('Z','+00:00'))-START).total_seconds()/60)
                 for k in ('timestamp_utc','end_utc_exclusive')]
            assert a==cursor[person] and a<b
            cursor[person]=b
            if e['location']=='home':
                reconstructed[int(not adults[ids.index(person)]),a:b]+=1
    assert set(cursor.values())=={N} and np.array_equal(counts,reconstructed)
    school=(record.get('school_record') or {}).get('values',{})
    household={'home_id':hid,'district':home['Neighbourhood'],'parcel_id':home['Parcel ID'],
               'building_id':home['Building ID'],'meter_id':home['Meter ID'],'adults':int(adults.sum()),
               'children':int((~adults).sum()),'gross_household_income_2015_CAD':home['2015 gross household income (CAD)'],
               'weekday_absences':home['Weekday occupancy'],'weekend_absences':home['Weekend occupancy']}
    for k in ('Bus boarding','Bus return','Preschool weekday away','Early dismissal weekday','School closure weekday','Summer weekday'):
        household[k.lower().replace(' ','_')]=school.get(k)
    residents=[]
    for p in people:
        adult=p.get('row',{})
        resident={'resident_id':p['id'],'home_id':hid,'age_group':p['group'],
                  'id_origin':'workbook' if adult else 'production child index'}
        for k in ('Occupation or main activity','Labour force status','Employer or household','Usual workplace',
                  'Usual workdays','Paid work periods','Weekday periods away','Weekend periods away','Schedule or role details'):
            resident[k.lower().replace(' ','_')]=adult.get(k)
        residents.append(resident)
    return hid,household,residents,len(rows)


def generate(output=None):
    target=Path(output) if output is not None else RELEASE/"residents"
    target.parent.mkdir(parents=True,exist_ok=True)
    records=json.loads((INPUT/'records.json').read_text())
    homes=sorted(records)
    assert homes==[f'SYN-H{i:02d}' for i in range(1,57)]
    with TemporaryDirectory(dir=target.parent,prefix='.resident-export-') as tmp:
        folder=Path(tmp)
        (folder/'activity-logs').mkdir()
        with ProcessPoolExecutor(max_workers=6) as pool:
            results=list(pool.map(home_export,[(h,records[h],folder) for h in homes]))
        rosters=[[r[1] for r in results],[person for r in results for person in r[2]]]
        for name,records_out in zip(['household-metadata.csv','resident-metadata.csv'],rosters):
            frame=pd.DataFrame(records_out)
            frame.insert(0,'datetime_local',CLOCK[1]);frame.insert(0,'timestamp_utc',CLOCK[0])
            frame.to_csv(folder/name,index=False)
        assert len(rosters[1])==len({p['resident_id'] for p in rosters[1]})==124
        mats=[np.load(folder/(h+'.npy'),mmap_mode='r') for h in homes]
        offset=0
        source=RELEASE/'household-occupancy-minute.csv'
        for frame in pd.read_csv(source,chunksize=32768):
            end=offset+len(frame)
            parts=[np.column_stack([m[k,offset:end] for m in mats]) for k in range(2)]
            np.testing.assert_array_equal(parts[0]+parts[1],frame[homes].to_numpy())
            for name,data in zip(OCC,parts):
                out=pd.concat([frame.iloc[:,:2].reset_index(drop=True),pd.DataFrame(data,columns=homes)],axis=1)
                out.to_csv(folder/name,index=False,mode='a',header=offset==0)
            offset=end
        assert offset==N
        paths=[folder/name for name in OCC]+[source]
        for a,c,total in zip(*(pd.read_csv(path,chunksize=32768) for path in paths),strict=True):
            assert a.iloc[:,:2].equals(total.iloc[:,:2]) and c.iloc[:,:2].equals(total.iloc[:,:2])
            np.testing.assert_array_equal(a[homes].to_numpy()+c[homes].to_numpy(),total[homes].to_numpy())
        for h in homes:(folder/(h+'.npy')).unlink()
        counts={h:n for h,_,_,n in results}
        files={p.relative_to(folder).as_posix():sha(p) for p in sorted(folder.rglob('*')) if p.is_file()}
        receipt={'homes':len(homes),'residents':len(rosters[1]),'minutes_per_home':offset,
                 'presence_mismatch_home_minutes':0,'ledger_rows_by_home':counts,
                 'frozen_records_sha256':sha(INPUT/'records.json'),'occupancy_source_sha256':sha(source),'files':files}
        (folder/'validation.json').write_text(json.dumps(receipt,indent=2)+'\n')
        for path in sorted(folder.rglob('*')):
            if path.is_file():
                dest=target/path.relative_to(folder)
                dest.parent.mkdir(parents=True,exist_ok=True)
                path.replace(dest)
        print(len(homes),len(rosters[1]),sum(counts.values()),flush=True)


if __name__=='__main__':
    generate()
