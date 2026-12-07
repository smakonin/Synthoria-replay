"""Canonical time prefixes for DS23's annual, daily, block and static records.

Original columns and string values are retained. Period starts and daily join
anchors are explicit; timeless records have paired empty timestamps. These
labels do not invent weather observation instants, invoice dates or scenarios.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
RELEASE=ROOT/'final_dataset'
LOCAL=timezone(timedelta(hours=-8))
PREFIX=['timestamp_utc','datetime_local']
ANNUAL=('annual-water-balance-litres.csv','ccid-annual-billing.csv',
        'intake-operations-annual.csv','intake-storage-scenarios.csv')
STATIC=('gravity-service-screen.csv','validation-scores.csv','validation-summary.csv')
SPECS={
    **{'cedar-creek-watershed/'+n:{'grain':'annual','source_field':'year',
        'meaning':'Start of the labelled calendar year on the fixed UTC-08:00 clock. Scenario identifiers remain separate; this is not an observation or invoice instant.'} for n in ANNUAL},
    **{'cedar-creek-watershed/'+n:{'grain':'static','source_field':None,
        'meaning':'Timeless design or full-period validation summary; both timestamps are empty. No observation instant or effective date is assigned.'} for n in STATIC},
    'cedar-creek-watershed/watershed-observations-daily.csv':{'grain':'daily','source_field':'observation_date',
        'meaning':'Midnight of observation_date used only as a fixed-clock daily join anchor. Original observation_date, observation_interval, station identifiers, values and quality flags retain their source meaning; this is not the measurement/observation instant.'},
    'cedar-creek-watershed/gap-estimates.csv':{'grain':'daily','source_field':'observation_date',
        'meaning':'Midnight date-join anchor for an estimate of the labelled observation_date. This is not the time the estimate was computed or a measured observation.'},
    'cedar-creek-watershed/validation-blocks.csv':{'grain':'block_start','source_field':'start_date',
        'meaning':'Midnight of the inclusive validation start_date; the existing end_date is also inclusive. The timestamp is a validation-block anchor, not a measured event.'},
    'facilities-fixed/grasshoppers-ccid-quarterly-bills.csv':{'grain':'quarterly','source_field':'year,calendar_quarter',
        'meaning':'Start of the labelled calendar quarter on the fixed UTC-08:00 clock. Amounts cover that quarter; this is not an invoice, due or payment date.'},
    'township-addresses.csv':{'grain':'static','source_field':None,
        'meaning':'Timeless synthetic address register; both timestamps are empty. No creation or effective date is inferred.'},
}


def digest(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def payload_digest(fields,rows):
    return hashlib.sha256(json.dumps([fields,rows],ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def expected_prefix(relative_name,row):
    spec=SPECS[relative_name]
    if spec['grain']=='static':return ['', '']
    if spec['grain'] in ('annual','quarterly'):
        year=int(row['year'])
        if year not in (2015,2016,2017):raise ValueError('Year outside the release: '+relative_name)
        month=1
        if spec['grain']=='quarterly':
            quarter=int(row['calendar_quarter'])
            if quarter not in (1,2,3,4):raise ValueError('Invalid calendar quarter')
            month=1+3*(quarter-1)
        day=date(year,month,1)
    else:
        label=row[spec['source_field']]
        day=date.fromisoformat(label)
        if day.isoformat()!=label or not date(2015,1,1)<=day<=date(2017,12,31):
            raise ValueError('Invalid/out-of-window date anchor: '+relative_name)
    local=datetime.combine(day,datetime.min.time(),LOCAL)
    return [local.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z'),
            local.isoformat(sep=' ',timespec='seconds')]


def read_payload(path):
    raw=Path(path).read_bytes()
    reader=csv.reader(io.StringIO(raw.decode('utf-8-sig'),newline=''))
    header=next(reader);rows=list(reader)
    if len(set(header))!=len(header) or any(len(r)!=len(header) for r in rows):
        raise ValueError('Duplicate columns or malformed row: '+str(path))
    has_prefix=header[:2]==PREFIX
    if not has_prefix and any(k in header for k in PREFIX):raise ValueError('Partial/misplaced timestamp prefix')
    return raw,header[2:] if has_prefix else header,[r[2:] if has_prefix else r for r in rows],rows if has_prefix else None


def prepare_file(path,relative_name):
    path=Path(path);raw,fields,rows,current=read_payload(path)
    prefixes=[expected_prefix(relative_name,dict(zip(fields,r))) for r in rows]
    matrix=[PREFIX+fields]+[a+b for a,b in zip(prefixes,rows)]
    return {'path':str(path.resolve()),'relative_name':relative_name,
            'before_sha256':hashlib.sha256(raw).hexdigest(),'original_fields':fields,
            'original_rows':rows,'rows':len(rows),'original_cells_sha256':payload_digest(fields,rows),
            'time_definition':SPECS[relative_name],'matrix':matrix,
            'line_ending':'\r\n' if b'\r\n' in raw else '\n',
            'already_normalized':current is not None and current==matrix[1:]}


def normalize_file(path,relative_name):
    """Idempotent post-write hook for the existing Python dataset generators."""
    path=Path(path);plan=prepare_file(path,relative_name)
    if not plan['already_normalized']:
        stream=io.StringIO(newline='');writer=csv.writer(stream,lineterminator=plan['line_ending'])
        writer.writerows(plan['matrix'])
        if digest(path)!=plan['before_sha256']:raise RuntimeError('CSV changed during normalization: '+str(path))
        temporary=path.with_name('.'+path.name+'.time-prefix-partial')
        temporary.write_text(stream.getvalue(),encoding='utf-8',newline='');temporary.replace(path)
    result=prepare_file(path,relative_name)
    if not result['already_normalized'] or result['original_cells_sha256']!=plan['original_cells_sha256']:
        raise RuntimeError('Normalization did not preserve every original field and value')
    return {'path':relative_name,'rows':plan['rows'],'sha256':digest(path),
            'original_cells_sha256':plan['original_cells_sha256'],'time_definition':SPECS[relative_name]}


def schema(release=RELEASE):
    return {'prefix':PREFIX,'clock':'UTC labels paired with human-readable fixed UTC-08:00 local time; no seasonal clock changes.',
            'empty_timestamps':'Paired empty strings mean no temporal applicability, not missing measurements.',
            'original_data':'All original columns follow the two prefix columns in their original order. All original values, blanks, date labels and quality flags are retained.',
            'files':{n:{**SPECS[n],'original_columns':read_payload(Path(release)/n)[1]} for n in SPECS}}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release',type=Path,default=RELEASE)
    parser.add_argument('--plan',type=Path,help='Write a non-mutating plan for CSV authoring/inspection')
    parser.add_argument('--verify',action='store_true',help='Verify without changing the CSVs')
    parser.add_argument('--schema-output',type=Path)
    args=parser.parse_args()
    if args.plan:
        args.plan.parent.mkdir(parents=True,exist_ok=True)
        args.plan.write_text(json.dumps({'files':[prepare_file(args.release/n,n) for n in SPECS]},ensure_ascii=False)+'\n')
        print('Prepared twelve exact string-preserving CSV plans.');return
    if args.schema_output:
        args.schema_output.write_text(json.dumps(schema(args.release),indent=2,ensure_ascii=False)+'\n')
    for n in SPECS:
        if args.verify:
            plan=prepare_file(args.release/n,n)
            if not plan['already_normalized']:raise ValueError('Invalid/missing time prefix: '+n)
            print(n,plan['rows'],'verified')
        else:print(json.dumps(normalize_file(args.release/n,n)))


if __name__=='__main__':main()
