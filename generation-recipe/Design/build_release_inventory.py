"""Build the DS23 release inventory and coverage report from a release directory."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import csv
import hashlib
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import normalize_release_registers as registers
import audit_release_series as series
from audit_release_records import (REGISTERED, UTILITY_EVENTS, audit_records,
                                   dependency_paths, is_registered)

HERE = Path(__file__).resolve().parent
DEFAULT = HERE.parent / 'final_dataset'
INVENTORY = 'release-inventory.csv'
REPORT = 'ds23-coverage.json'
OUTPUTS = {INVENTORY, REPORT}
FIELDS = ('timestamp_utc','datetime_local','path','format','role','bytes','sha256','integrity_status',
          'rows','expected_rows','interval_seconds','first_utc','last_utc','first_local','last_local',
          'observed_local_offsets','clock_status','coverage_status','csv_time_prefix','fixed_clock_counterpart','note')
LEGACY_REPLACEMENTS = {name: 'facilities-fixed/'+name.replace('-2015-2017','') for name in series.LEGACY}
HDF = {'synthoria.h5','west-hydro/west-hydro.h5'}
SUPPORT_FILES = {'README.md', 'Synthoria Home Inputs.xlsx','synthoria-township-map.pdf','synthoria-township-map.geojson',
                 'synthoria-home-floor-plans.pdf','synthoria-facility-layouts.pdf','synthoria-electricity-service.pdf','ds22-validation.json',
                 'household-state-validation.json','household-electricity/generation-manifest.json'}


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def read_json(path):
    return json.loads(path.read_text())


def payload(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()
                  and not any(part.startswith('.') for part in p.relative_to(root).parts)
                  and p.relative_to(root).as_posix() not in OUTPUTS)


RESIDENT_ROSTERS = {'residents/household-metadata.csv', 'residents/resident-metadata.csv'}
RESIDENT_LOGS = {f'residents/activity-logs/SYN-H{i:02d}.csv' for i in range(1,57)}


def required_files():
    homes = {f'household-electricity/SYN-H{i:02d}-{suffix}.csv' for i in range(1,57)
             for suffix in ('minute-power','quarter-hour-energy')}
    net = {f'west-hydro/{stem}-{year}.csv' for year in (2015,2016,2017)
           for stem in ('meter-voltages','west-hydro-power')}
    fixed = {'facilities-fixed/'+name for name in series.FIXED_FACILITIES}
    utility_events={n for n in UTILITY_EVENTS if not n.endswith('-bath-trials.csv')}
    return (homes | net | fixed | RESIDENT_ROSTERS | RESIDENT_LOGS | series.RESIDENT_OCCUPANCY |
            {'residents/validation.json'} | HDF | REGISTERED | utility_events | series.HOUSEHOLD_UTILITY_WIDE | SUPPORT_FILES | set(series.LEGACY) |
            {'operating-calendar.csv','household-cold-water-inlet-daily.csv',
             'household-occupancy-minute.csv','household-indoor-temperature-minute.csv',
             'west-hydro/simulation-summary.json','west-hydro/independent-validation.json',
             'west-hydro/input-provenance.json','west-hydro/residential-hdf5-crosscheck.json',
             'household-utilities-generation.json','household-heating-efficiency.json','household-water-heater-schema.json',
             'household-utility-bills/billing-validation.json','household-utility-bills/independent-billing-checks.json'} |
            {'facilities-fixed/'+n+'.json' for n in ('faux-mill-fixed-validation','faux-mill-fixed-independent-checks',
              'grasshoppers-water-gas-validation','grasshoppers-public-ev-validation','grasshoppers-public-ev-quarter-hour-validation','public-ev-ledger-independent-checks')})


def existing_hashes(root):
    """Use prior published receipts as a second identity check wherever they cover a file."""
    expected = {}
    def add(name, value):
        expected.setdefault(name,set()).add(value)
    def receipt(name):
        return read_json(root/name) if (root/name).is_file() else {}
    combined = receipt('ds22-validation.json')
    if combined:
        add('synthoria.h5',combined['sha256'])
        for name,h in combined['network_register_sha256'].items(): add(name,h)
        for h in combined['household']['per_home']:
            for name,sha in h['source_sha256'].items(): add('household-electricity/'+name,sha)
        for name,key in [('file-inventory','file_inventory_sha256'),('channel-inventory','channel_inventory_sha256')]:
            add('household-electricity/'+name+'.csv',combined['household'][key])
        for row in [*combined['facility']['sites'].values(),combined['facility']['session_ledger']]:
            add('facilities-fixed/'+row['source'],row['source_sha256'])
        for name,sha in combined['network']['source_sha256'].items(): add('west-hydro/'+name,sha)
    for name,row in receipt('west-hydro/simulation-summary.json').get('files',{}).items():
        add('west-hydro/'+name,row['sha256'])
    for row in receipt('household-state-validation.json').get('fields',{}).values(): add(row['file'],row['sha256'])
    utility=receipt('household-utilities-generation.json')
    for row in utility.get('wide_files',[]):add(row['path'],row['sha256'])
    if utility.get('assignment_sha256'):add('household-heating-efficiency.json',utility['assignment_sha256'])
    resident_proof = receipt('residents/validation.json')
    if resident_proof:
        add('household-occupancy-minute.csv', resident_proof['occupancy_source_sha256'])
    for name, checksum in resident_proof.get('files', {}).items():
        add('residents/'+name, checksum)
    return expected


def grid_check(args):
    root, name = args
    try:
        return name,series.audit(root/name,name)
    except (ValueError, KeyError, IndexError, UnicodeError, OSError) as e:
        return name,dict(coverage_status='failed',clock_status='unverified',note=str(e))


def role_for_regular(name):
    if name.startswith('lawn-water/'): return 'parcel_irrigation_series'
    if name.startswith('cedar-creek-watershed/'): return 'watershed_water_series'
    if name.startswith('scenario-inputs/'): return 'township_scenario_input'
    if name in series.LEGACY: return 'historical_facility'
    if name=='operating-calendar.csv': return 'operating_calendar'
    if name.startswith('west-hydro/'): return 'annual_network_series'
    if name.startswith('facilities-fixed/'): return 'fixed_facility_series'
    if name.startswith('household-electricity/'): return 'household_meter_series'
    if name in series.RESIDENT_OCCUPANCY:return 'resident_occupancy_series'
    if name in series.HOUSEHOLD_UTILITY_WIDE:return 'household_utility_series'
    return 'household_model_input' if 'inlet-daily' in name else 'household_state_series'


def inspect_file(root, name, grids, archives, expected, *, fingerprint=None, reused_row=None):
    path=root/name
    row=dict(path=name,format=path.suffix.lstrip('.').lower(),bytes=path.stat().st_size,
             clock_status='not_applicable',coverage_status='not_applicable',csv_time_prefix='not_applicable',
             timestamp_utc='',datetime_local='')
    hdf_details = None
    if name in grids:
        row.update(grids[name],role=role_for_regular(name))
    elif name in HDF:
        archive=archives[name]
        row.update({k:v for k,v in archive.items() if k!='details'},role='electrical_archive')
        hdf_details=archive.get('details',{})
    elif name.startswith(registers.PREFIX):
        original=name[len(registers.PREFIX):]
        try:
            count=registers.check_or_write(original,root,True)
            row.update(rows=count,role='normalized_register',coverage_status='records_verified',
                       clock_status='not_applicable' if original in registers.STATIC else 'fixed_utc_minus_08',
                       note='Every field and both time labels checked against '+original)
        except (ValueError, OSError, KeyError) as e:
            row.update(role='normalized_register',coverage_status='failed',clock_status='unverified',note=str(e))
    elif name.startswith('scenario-inputs/') and path.suffix=='.csv':
        proof_path=root/'scenario-inputs/validation.json'
        proof=read_json(proof_path).get('files',{}).get(path.name,{}) if proof_path.exists() else {}
        ok=proof.get('sha256')==(fingerprint or digest(path))
        row.update(role='scenario_input_register',rows=proof.get('rows',''),
                   coverage_status='records_verified' if ok else 'failed',
                   clock_status='not_applicable' if path.name in ('donor-pair-fields.csv','home-run-configurations.csv') else 'fixed_utc_minus_08',
                   note='Checked against scenario-inputs/validation.json')
    elif name in RESIDENT_LOGS | RESIDENT_ROSTERS:
        receipt_path = root/'residents/validation.json'
        proof = read_json(receipt_path) if receipt_path.is_file() else {}
        local = path.relative_to(root/'residents').as_posix()
        current = fingerprint or digest(path)
        verified = proof.get('files', {}).get(local) == current
        is_log = name in RESIDENT_LOGS
        count = (proof.get('ledger_rows_by_home', {}).get(path.stem, '') if is_log
                 else proof.get('homes' if name.endswith('household-metadata.csv') else 'residents', ''))
        row.update(rows=count, sha256=current, role='resident_activity_ledger' if is_log else 'resident_metadata',
                   clock_status='fixed_utc_minus_08' if verified else 'unverified',
                   coverage_status='records_verified' if verified else 'failed',
                   note='Compared to resident export receipt covering roster joins, full-period presence and source event IDs.')
    elif reused_row is not None and path.suffix=='.csv':
        row.update({k:v for k,v in reused_row.items() if k not in ['timestamp_utc','datetime_local','bytes','integrity_status','csv_time_prefix']})
        row['bytes']=path.stat().st_size
    elif path.suffix=='.csv':
        try:
            result=audit_records(path,name,root)
        except (ValueError, IndexError, KeyError, FileNotFoundError, csv.Error) as e:
            result=dict(role='supplemental_csv',coverage_status='failed',clock_status='unverified',note=str(e))
        row.update(result or dict(role='unclassified_csv',coverage_status='needs_review',clock_status='unverified',
                                  note='Assign an audit rule for this CSV before treating its coverage as verified.'))
    elif path.suffix.lower() in ('.h5','.hdf5'):
        row.update(role='unclassified_archive',coverage_status='needs_review',clock_status='unverified',note='No coverage rule for this archive.')
    else:
        role={'.xlsx':'design_workbook','.pdf':'release_figure','.geojson':'spatial_metadata','.md':'documentation','.txt':'documentation',
              '.json':'provenance_or_validation'}.get(path.suffix.lower(),'other_artifact')
        row.update(role=role,note='Versioned supporting artifact. No regular observation axis is expected.')
    if path.suffix=='.csv' or name.endswith('.csv.gz') and name in grids:
        if name.endswith('.csv.gz'):
            row['format'] = 'csv.gz'
        opener = gzip.open if name.endswith('.gz') else open
        with opener(path, 'rt', encoding='utf-8-sig', newline='') as f:
            head=next(csv.reader(f),[])
        if head[:2]==['timestamp_utc','datetime_local']: row['csv_time_prefix']='present'
        elif name=='lawn-water/parcel-minute-litres.csv': row['csv_time_prefix']='fixed_offset_local_timestamp'
        elif name in series.LEGACY: row['csv_time_prefix']='historical_schema'
        elif row.get('role')=='source_observations':row['csv_time_prefix']='source_observation_schema'
        elif name.startswith('pv-warmup-2014-12-'): row['csv_time_prefix']='initialization_source_schema'
        elif name in registers.ORIGINALS and (root/registers.PREFIX/name).is_file():
            row.update(csv_time_prefix='preserved_register_schema',fixed_clock_counterpart=registers.PREFIX+name)
        else: row['csv_time_prefix']='pending'
    if name in series.LEGACY: row['fixed_clock_counterpart']=LEGACY_REPLACEMENTS[name]
    if 'sha256' not in row: row['sha256']=fingerprint or digest(path)
    previous=expected.get(name,set())
    row['integrity_status']=('verified' if previous=={row['sha256']} else 'mismatch') if previous else row.get('integrity_status','fingerprinted')
    return row,hdf_details


def count_by(rows, field):
    return dict(sorted(Counter(r[field] for r in rows).items()))


def _fingerprint(args):
    root,name=args
    return name,digest(root/name)


def load_reuse(report_path):
    """Authenticate old inventory rows against the old coverage report's hash."""
    report_path=Path(report_path)
    report=read_json(report_path)
    inventory=report_path.parent/INVENTORY
    if not report.get('inventory_sha256') or not inventory.is_file() or digest(inventory)!=report['inventory_sha256']:
        raise ValueError('Reuse report lacks a matching SHA-256-anchored prior inventory CSV')
    if report.get('first_utc')!='2015-01-01T08:00:00Z' or report.get('exclusive_end_utc')!='2018-01-01T08:00:00Z':
        raise ValueError('Reuse report covers a different calendar')
    with inventory.open(newline='',encoding='utf-8-sig') as stream:
        rows={r['path']:r for r in csv.DictReader(stream)}
    if len(rows)!=report['file_count']:
        raise ValueError('Prior inventory count differs from its coverage report')
    return report,rows,dict(report_path=str(report_path.resolve()),report_sha256=digest(report_path),
                            inventory_path=str(inventory.resolve()),inventory_sha256=report['inventory_sha256'])


def dependencies_unchanged(name,old_rows,current_hashes):
    dependencies=dependency_paths(name)
    if name in HDF:
        dependencies+=['ds22-validation.json'] if name=='synthoria.h5' else ['west-hydro/simulation-summary.json']
    return all(dep in old_rows and current_hashes.get(dep)==old_rows[dep]['sha256'] for dep in dependencies)


def reusable_regular(name,evidence,old_rows,current_hashes):
    old=old_rows.get(name,{})
    grid=series.regular_spec(name)
    if not grid or evidence.get('sha256')!=current_hashes.get(name) or old.get('sha256')!=current_hashes.get(name):return False
    expected=int((grid.stop-grid.start).total_seconds())//grid.seconds
    return (evidence.get('coverage_status')=='complete' and evidence.get('clock_status') not in ['unverified','mismatch','failed']
            and evidence.get('rows')==evidence.get('expected_rows')==expected
            and evidence.get('interval_seconds')==grid.seconds
            and all(str(evidence.get(k,''))==old.get(k,'') for k in ['rows','expected_rows','interval_seconds','clock_status','coverage_status'])
            and dependencies_unchanged(name,old_rows,current_hashes))


def reuse_archive(name,old_report,old_rows,current_hashes):
    """The report stores HDF detail; its hash-anchored inventory stores top fields."""
    old=old_rows.get(name,{})
    detail=old_report.get('hdf5_evidence',{}).get(name)
    if (not detail or old.get('sha256')!=current_hashes.get(name) or old.get('coverage_status')!='complete'
            or old.get('clock_status')!='fixed_utc_minus_08' or detail.get('clock_errors') or detail.get('coverage_errors')
            or not dependencies_unchanged(name,old_rows,current_hashes)):
        return None
    archive={k:v for k,v in old.items() if k not in ['timestamp_utc','datetime_local','path','format','role','csv_time_prefix','fixed_clock_counterpart'] and v!=''}
    for key in ['bytes','rows','expected_rows']:
        if key in archive:archive[key]=int(archive[key])
    archive['details']=detail
    return archive


def load_hdf_audit(path):
    """Load a separately computed fresh HDF audit, with a report-hash sidecar."""
    path=Path(path)
    anchor=path.with_suffix('.sha256')
    if not anchor.is_file() or anchor.read_text().strip()!=digest(path):
        raise ValueError('Fresh HDF audit report has no matching SHA-256 sidecar')
    report=read_json(path)
    if report.get('audit_script_sha256')!=digest(HERE/'audit_release_hdf.py'):
        raise ValueError('Fresh HDF proof was produced by a different auditor version')
    return report,dict(path=str(path.resolve()),sha256=digest(path))


def reusable_fresh_hdf(name,report,current_hashes,root):
    proof=report.get('evidence',{}).get(name)
    deps=report.get('dependency_sha256',{}).get(name)
    if not proof or not deps:return None
    if (proof.get('sha256')!=current_hashes.get(name) or proof.get('bytes')!=(root/name).stat().st_size
            or proof.get('coverage_status')!='complete' or proof.get('clock_status')!='fixed_utc_minus_08'
            or proof.get('integrity_status')!='verified'
            or proof.get('details',{}).get('clock_errors') or proof.get('details',{}).get('coverage_errors')
            or any(current_hashes.get(dep)!=value for dep,value in deps.items())):
        return None
    return proof


def update_product_status(spec,rows,root):
    """Resolve only named utility products after their files pass coverage checks."""
    indexed={r['path']:r for r in rows}
    for product in spec['products']:
        rules=product.get('completion_requirements')
        if not rules:continue
        files=rules['files']
        complete=all(name in indexed for name in files)
        complete=complete and all(indexed[n]['coverage_status'] not in ['incomplete','failed','needs_review'] and indexed[n]['clock_status'] not in ['failed','mismatch','unverified'] and indexed[n]['integrity_status']!='mismatch' for n in files if n in indexed)
        for pattern,count in rules.get('pattern_counts',{}).items():
            found=[n for n in indexed if Path(n).match(pattern)]
            complete=complete and len(found)==count and all(indexed[n]['coverage_status'] not in ['failed','needs_review','incomplete'] and indexed[n]['integrity_status']!='mismatch' for n in found)
        if complete and product['milestone'] in ['DS13','DS14']:
            receipt=read_json(root/'household-utilities-generation.json')
            complete=(receipt.get('homes')==56 and receipt.get('minute_rows_per_wide_file')==1578240
                      and receipt.get('days')==1096 and {r['home_id'] for r in receipt.get('home_reports',[])}=={f'SYN-H{i:02d}' for i in range(1,57)})
        if product['id']=='csv-time-prefix':
            complete=complete and not any(r['csv_time_prefix']=='pending' for r in rows)
        if complete and product['milestone']=='DS15':
            proof=read_json(root/'household-utility-bills/independent-billing-checks.json')
            complete=all(proof.get(k)==v for k,v in [('electricity_bills_independently_recomputed',2016),
                 ('gas_bills_independently_recomputed',2016),('water_fee_rows_checked',168),
                 ('annual_rows_reconciled',168),('all_line_items_and_credit_banks_match',True)])
        product['status']='complete' if complete else 'partial'
        product['completion_check']='Required filenames, home/event coverage and exact current content checks passed.' if complete else 'Required files or their coverage checks remain incomplete.'
    return spec


def assemble(root, workers, output, cache=None, reuse_report=None, hdf_audit_report=None):
    names=payload(root)
    snapshot={n:((root/n).stat().st_size,(root/n).stat().st_mtime_ns) for n in names}
    regular=[n for n in names if series.regular_spec(n)]
    current_hashes={};old_rows={};reused_records={};reuse_info=None
    fresh_hdf={};fresh_info=None
    if hdf_audit_report is not None:
        if cache is not None:raise ValueError('Explicit coverage cache and a fresh HDF report cannot be combined')
        fresh_hdf,fresh_info=load_hdf_audit(hdf_audit_report)
    if reuse_report is not None:
        if cache is not None:raise ValueError('Use either explicit coverage cache or --reuse-report, not both')
        previous,old_rows,reuse_info=load_reuse(reuse_report)
        with ProcessPoolExecutor(max_workers=workers) as pool:
            current_hashes=dict(pool.map(_fingerprint,[(root,n) for n in names]))
        grids={n:e for n,e in previous.get('regular_csv_evidence',{}).items()
               if n in regular and reusable_regular(n,e,old_rows,current_hashes)}
        needed=[n for n in regular if n not in grids]
        with ProcessPoolExecutor(max_workers=workers) as pool:
            grids.update(dict(pool.map(grid_check,[(root,n) for n in needed])))
        archives={}
        for name in sorted(HDF&set(names)):
            proof=reusable_fresh_hdf(name,fresh_hdf,current_hashes,root) or reuse_archive(name,previous,old_rows,current_hashes)
            if proof is not None:archives[name]=proof
            else:
                try:
                    import audit_release_hdf
                    archives[name]=audit_release_hdf.audit(root/name,name,root)
                except (ValueError,IOError,KeyError,IndexError,TypeError) as e:archives[name]=dict(coverage_status='failed',clock_status='unverified',note=str(e))
        for name in names:
            old=old_rows.get(name,{})
            if (name not in regular and name not in HDF and Path(name).suffix=='.csv' and is_registered(name)
                and old.get('sha256')==current_hashes[name] and old.get('coverage_status') not in ['failed','needs_review','incomplete']
                and old.get('clock_status') not in ['unverified','mismatch','failed'] and dependencies_unchanged(name,old_rows,current_hashes)):
                reused_records[name]=old
        reuse_info.update(current_files_SHA256_verified=len(current_hashes),
                          reused_regular_CSVs=len(regular)-len(needed),scanned_regular_CSVs=len(needed),
                          reused_HDF5_archives=sum(reusable_fresh_hdf(n,fresh_hdf,current_hashes,root) is None
                                                  and reuse_archive(n,previous,old_rows,current_hashes) is not None
                                                  for n in HDF&set(names)),
                          preaudited_HDF5_archives=sum(reusable_fresh_hdf(n,fresh_hdf,current_hashes,root) is not None for n in HDF&set(names)),
                          reused_record_CSVs=len(reused_records))
    elif cache is None:
        import audit_release_hdf
        with ProcessPoolExecutor(max_workers=workers) as pool:
            grids=dict(pool.map(grid_check,[(root,n) for n in regular]))
        archives={}
        for n in sorted(HDF & set(names)):
            proof=None
            if n in fresh_hdf.get('evidence',{}):
                fresh_hashes={n:digest(root/n),**{dep:digest(root/dep) for dep in fresh_hdf.get('dependency_sha256',{}).get(n,{})}}
                proof=reusable_fresh_hdf(n,fresh_hdf,fresh_hashes,root)
            if proof is not None:
                archives[n]=proof
                continue
            try:
                archives[n]=audit_release_hdf.audit(root/n,n,root)
            except (ValueError, IOError, KeyError, IndexError, TypeError) as e:
                archives[n]=dict(coverage_status='failed',clock_status='unverified',note=str(e))
    else:
        grids,archives=cache
        for group, targets in [(grids,set(regular)),(archives,HDF & set(names))]:
            if set(group)!=targets or any(digest(root/n)!=group[n]['sha256'] for n in group):
                raise ValueError('Coverage evidence does not match the exact current file contents')
    expected=existing_hashes(root)
    rows=[];hdf={}
    for name in names:
        row,details=inspect_file(root,name,grids,archives,expected,fingerprint=current_hashes.get(name),reused_row=reused_records.get(name))
        rows.append(row)
        if details is not None: hdf[name]=details
    spec=read_json(HERE/'ds23-expected-products.json')
    spec=update_product_status(spec,rows,root)
    for product in spec['products']:
        product['candidate_files_for_review']=sorted({p.relative_to(root).as_posix() for pattern in product['candidate_patterns']
            for p in root.glob(pattern) if p.is_file() and p.relative_to(root).as_posix() in names
            and p.relative_to(root).as_posix() not in product['release_evidence']})
    required_products={n for p in spec['products'] for n in p.get('completion_requirements',{}).get('files',[])}
    missing=sorted((required_products | required_files() | set(expected))-set(names))
    normalized=[r for r in rows if r['path'] in grids and r['role'] not in ('historical_facility','operating_calendar')]
    pending=[r['path'] for r in rows if r['csv_time_prefix']=='pending']
    issues=[r['path'] for r in rows if r['clock_status'] in ('failed','mismatch','unverified') or
            r['coverage_status'] in ('incomplete','failed','needs_review') or r['integrity_status']=='mismatch']
    report=dict(milestone='DS23',scope='All regular, non-hidden files recursively under final_dataset, excluding the two generated inventory files listed below.',
                inventory_files=sorted(OUTPUTS),first_utc='2015-01-01T08:00:00Z',exclusive_end_utc='2018-01-01T08:00:00Z',
                fixed_local_offset='-08:00',target_days=1096,minutes=1578240,quarter_hours=105216,
                file_count=len(rows),payload_bytes=sum(r['bytes'] for r in rows),file_count_by_format=count_by(rows,'format'),
                roles=count_by(rows,'role'),coverage_status_counts=count_by(rows,'coverage_status'),
                csv_prefix_counts=count_by([r for r in rows if r['format'] in ('csv','csv.gz')],'csv_time_prefix'),
                hashes=count_by(rows,'integrity_status'),regular_csv_files=len(grids),regular_csv_rows=sum(r.get('rows',0) or 0 for r in grids.values()),
                canonical_regular_csv_files=len(normalized),canonical_regular_csv_rows=sum(r.get('rows',0) or 0 for r in normalized),
                missing_required_files=missing,failed_or_unreviewed=issues,pending_normalized_prefix=pending,
                regular_csv_evidence=grids,hdf5_evidence=hdf,
                known_product_status_counts=count_by(spec['products'],'status'),reviewed_products=spec['products'],
                separate_milestone_work=spec['other_milestones'])
    if reuse_info is not None:report['incremental_reuse']=reuse_info
    if fresh_info is not None:report['fresh_HDF_audit_report']=fresh_info
    report['collection_status']='in_progress' if (missing or issues or pending or any(p['status']!='complete' for p in spec['products'])) else 'complete'
    current=set(payload(root))
    changed=current ^ set(snapshot)
    changed.update(n for n in current & set(snapshot) if ((root/n).stat().st_size,(root/n).stat().st_mtime_ns)!=snapshot[n])
    if changed:
        raise RuntimeError('Release changed during scan: '+', '.join(sorted(changed)))
    output.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=output) as tmp:
        temp=Path(tmp)
        with (temp/INVENTORY).open('w',newline='',encoding='utf-8') as stream:
            writer=csv.DictWriter(stream,fieldnames=FIELDS,extrasaction='ignore',lineterminator='\n')
            writer.writeheader();writer.writerows(rows)
        report['inventory_sha256']=digest(temp/INVENTORY)
        (temp/REPORT).write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
        (temp/INVENTORY).replace(output/INVENTORY)
        (temp/REPORT).replace(output/REPORT)
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release',type=Path,default=DEFAULT)
    parser.add_argument('--output',type=Path,help='Defaults to the release directory')
    parser.add_argument('--workers',type=int,default=4)
    parser.add_argument('--reuse-report',type=Path,help='Prior coverage report with its SHA-anchored inventory CSV beside it; freshly hash every current payload, rescan new/changed files.')
    parser.add_argument('--hdf-audit-report',type=Path,help='Separately completed fresh HDF audit with matching .sha256 sidecar; current archive and dependency hashes are verified again.')
    args=parser.parse_args()
    result=assemble(args.release,args.workers,args.output or args.release,reuse_report=args.reuse_report,hdf_audit_report=args.hdf_audit_report)
    print(f"{result['file_count']} payload files; {len(result['missing_required_files'])} expected filenames absent; "
          f"{len(result['failed_or_unreviewed'])} failed or unreviewed file checks; DS23 {result['collection_status']}.")
