"""Compare cleanly regenerated bill records with the issued release.

Reference bills are comparison targets only. Every CSV cell is compared as the
issued string, preserving quantities, cents, date labels, ordering and blanks.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path

CSV_ROWS={
    'utility-bills.csv':4200,
    'electricity-bills.csv':2016,
    'gas-bills.csv':2016,
    'water-bills.csv':168,
    'utility-bills-annual.csv':168,
    'utility-accounts.csv':56,
    'electricity-daily.csv':56*1096,
    'west-hydro-residential-rates.csv':None,
    'bill-source-register.csv':None,
}
SUPPORT_FILES=('billing-source-provenance.json','README.txt',
               'independent-billing-checks.json','billing-validation.json')


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def read_csv(path):
    with path.open(newline='',encoding='utf-8-sig') as stream:
        reader=csv.reader(stream)
        header=next(reader)
        rows=list(reader)
    if len(header)!=len(set(header)) or any(len(row)!=len(header) for row in rows):
        raise ValueError('Malformed or duplicate CSV fields: '+str(path))
    return header,rows


def compare(generated,reference):
    generated=Path(generated).resolve();reference=Path(reference).resolve()
    if generated==reference:
        raise ValueError('Generated and comparison directories must differ')
    comparisons={};failures=[]
    for name,expected_rows in CSV_ROWS.items():
        first,second=generated/name,reference/name
        if not first.is_file() or not second.is_file():
            failures.append(name+': missing generated file or issued comparison target')
            comparisons[name]={'generated_exists':first.is_file(),'reference_exists':second.is_file()}
            continue
        gh,gr=read_csv(first);rh,rr=read_csv(second)
        byte_equal=digest(first)==digest(second)
        field_equal=gh==rh and gr==rr
        coverage_ok=expected_rows is None or len(gr)==expected_rows==len(rr)
        differences=[]
        if gh==rh:
            for row_index,(a,b) in enumerate(zip(gr,rr),1):
                for column,x,y in zip(gh,a,b):
                    if x!=y and len(differences)<30:
                        differences.append({'data_row':row_index,'field':column,
                                            'generated':x,'reference':y})
        item={'generated_rows':len(gr),'reference_rows':len(rr),
              'expected_rows':expected_rows,'header_and_every_cell_equal':field_equal,
              'required_row_coverage':coverage_ok,'byte_match':byte_equal,
              'generated_sha256':digest(first),'reference_sha256':digest(second),
              'first_differences':differences}
        if gh!=rh:item['headers']={'generated':gh,'reference':rh}
        comparisons[name]=item
        if not field_equal or not coverage_ok:failures.append(name)
    support={}
    for name in SUPPORT_FILES:
        first,second=generated/name,reference/name
        if first.is_file() and second.is_file():
            support[name]={'byte_match':digest(first)==digest(second),
                           'generated_sha256':digest(first),'reference_sha256':digest(second)}
    return {'scope':'All56 homes,2015–2017; issued bills are comparison targets, not calculation inputs.',
            'generated_directory':str(generated),'reference_directory':str(reference),
            'CSV_files_compared':len(comparisons),'CSV_byte_matches':sum(bool(r.get('byte_match')) for r in comparisons.values()),
            'all_CSV_headers_cells_and_required_counts_match':not failures,
            'failures':failures,'files':comparisons,'supporting_files':support,
            'excluded_historical_artifacts':['billing-change-summary.json'],
            'checker_sha256':digest(Path(__file__))}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('generated',type=Path)
    parser.add_argument('reference',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    proof=compare(args.generated,args.reference)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(proof,indent=2,ensure_ascii=False)+'\n')
    print(json.dumps({k:proof[k] for k in ['CSV_files_compared','CSV_byte_matches',
      'all_CSV_headers_cells_and_required_counts_match','failures']},indent=2))
    raise SystemExit(0 if proof['all_CSV_headers_cells_and_required_counts_match'] else 1)


if __name__=='__main__':main()
