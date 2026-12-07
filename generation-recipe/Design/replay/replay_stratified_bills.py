"""Clean bill replay using only frozen upstream electricity and fresh gas.

The old scoped H05 bill file is retained only as the production implementation's
comparison check. No issued bill or electricity daily cache drives a charge.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
from importlib.metadata import PackageNotFoundError,version
import json
from pathlib import Path
import platform
import sys
import time


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('work',type=Path)
    parser.add_argument('--reference',type=Path,required=True,
                        help='Issued bill directory, read only after generation for comparison')
    args=parser.parse_args();work=args.work.resolve();started=time.monotonic()
    cross=work/'Article/cross-domain';run=work/'.private/stratified-utilities-run'
    output=run/'release-staging/household-utility-bills'
    cache=work/'billing-electricity-cache'
    if output.exists() or cache.exists():
        raise FileExistsError('Clean replay requires new bill and electricity-cache directories')
    homes=[f'SYN-H{i:02d}' for i in range(1,57)]
    sources={}
    def source(path,role):
        if not path.is_file():raise FileNotFoundError(path)
        sources[str(path.relative_to(work))]={'role':role,'bytes':path.stat().st_size,'sha256':digest(path)}
    for name in ['township_bills.py','h05_bills.py','check_household_bills.py',
                 'rates/west-hydro-residential-rates.csv','rates/bill-source-register.csv',
                 'rates/billing-source-provenance.json']:
        source(cross/name,'frozen billing implementation or rate/source input')
    source(cross/'H05/utility-bills.csv','comparison-only legacy H05 electricity/water reference; not a calculation input')
    for name in ['western_gas_model.py','western-gas-rates.csv','ccid-water-rates.csv']:
        source(work/'Design'/name,'frozen dated tariff implementation/input')
    source(run/'input-cache/records.json','frozen household/account assignments')
    for home in homes:
        source(work/f'final_dataset/household-electricity/{home}-quarter-hour-energy.csv',
               'declared upstream directional electricity input')
        folder=run/'homes'/home
        source(folder/'gas-daily.csv','freshly regenerated adopted stratified daily fuel')
        source(folder/'gas-provenance.json','fresh gas source/assignment identity check')
    (work/'billing-replay-inputs.json').write_text(json.dumps(sources,indent=2)+'\n')
    sys.path[:0]=[str(cross),str(work),str(Path(__file__).resolve().parent)]
    import township_bills as bills
    import h05_bills
    import check_household_bills as independent
    from Design import western_gas_model
    for module,expected in [(bills,cross/'township_bills.py'),(h05_bills,cross/'h05_bills.py'),
                            (independent,cross/'check_household_bills.py'),
                            (western_gas_model,work/'Design/western_gas_model.py')]:
        if Path(module.__file__).resolve()!=expected.resolve():
            raise RuntimeError('Billing imported code outside the frozen replay: '+str(module.__file__))
    if bills.ROOT.resolve()!=work:
        raise RuntimeError('Billing input root is not the clean work directory')
    report=bills.generate(homes,run/'homes',output,
                         bills.load_records(run/'input-cache/records.json'),cache)
    independent.audit(output,run/'homes')
    audit=json.loads((output/'independent-billing-checks.json').read_text())
    for key,expected in [('electricity_bills_independently_recomputed',2016),
                         ('gas_bills_independently_recomputed',2016),
                         ('water_fee_rows_checked',168),('annual_rows_reconciled',168),
                         ('all_line_items_and_credit_banks_match',True)]:
        if audit.get(key)!=expected:raise AssertionError((key,audit.get(key),expected))
    cache_files=sorted(cache.glob('*-electricity-daily.json'))
    if len(cache_files)!=56:raise AssertionError('Not all56 electricity daily caches were freshly built')
    for path in cache_files:
        d=json.loads(path.read_text())
        if d['quarter_hour_rows']!=105216 or len(d['days'])!=1096:
            raise AssertionError('Fresh cache coverage differs: '+str(path))
    for name,before in sources.items():
        if digest(work/name)!=before['sha256']:
            raise RuntimeError('Replay input changed while billing: '+name)
    # Comparison targets are first read at this point, after generation/audit.
    from compare_stratified_bills import compare
    comparison=compare(output,args.reference)
    (work/'billing-replay-comparison.json').write_text(json.dumps(comparison,indent=2,ensure_ascii=False)+'\n')
    packages={}
    for name in ['numpy','pandas','openpyxl','h5py','tables']:
        try:packages[name]=version(name)
        except PackageNotFoundError:pass
    proof={'scope':'All56 adopted stratified household bills,2015–2017. Upstream electricity is an explicitly frozen input; daily gas is regenerated in this clean run.',
           'clean_billing_and_cache_directories_required':True,'issued_bills_used_as_calculation_input':False,
           'legacy_H05_reference_role':'Comparison-only production check on39 electricity/water rows; no charge/demand input.',
           'fresh_electricity_cache_files':len(cache_files),'fresh_electricity_quarter_hour_rows':56*105216,
           'bill_rows':report['combined_bill_rows'],'annual_rows':report['annual_rows'],
           'all_independent_arithmetic_checks_pass':True,
           'comparison':{k:comparison[k] for k in ['CSV_files_compared','CSV_byte_matches',
               'all_CSV_headers_cells_and_required_counts_match','failures']},
           'inputs_sha256':digest(work/'billing-replay-inputs.json'),
           'outputs_sha256':{p.name:digest(p) for p in sorted(output.iterdir()) if p.is_file()},
           'independent_audit_sha256':digest(output/'independent-billing-checks.json'),
           'comparison_sha256':digest(work/'billing-replay-comparison.json'),
           'python':platform.python_version(),'platform':platform.platform(),'packages':packages,
           'runner_sha256':digest(Path(__file__)),'elapsed_seconds':time.monotonic()-started}
    (work/'billing-clean-replay.json').write_text(json.dumps(proof,indent=2,ensure_ascii=False)+'\n')
    print(json.dumps(proof['comparison'],indent=2))
    if not comparison['all_CSV_headers_cells_and_required_counts_match']:
        raise SystemExit('Clean billing replay differs from the issued CSV fields; inspect the comparison receipt')


if __name__=='__main__':main()
