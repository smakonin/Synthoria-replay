# SPDX-License-Identifier: AGPL-3.0-only
"""Compare four NILMTK series with released CSVs for the first local hour."""
from __future__ import annotations

import argparse
import csv
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import platform
import sys
import warnings

import numpy as np
import pandas as pd
from nilmtk import DataSet

HERE=Path(__file__).resolve().parent
CASES=[(12,1,'power','house05-power.csv','NET_METER'),
       (68,1,'energy','house05-energy.csv','NET_METER'),
       (2,2,'power','public-ev-power.csv','PORT_1'),
       (6,2,'energy','public-ev-energy.csv','PORT_1')]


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
    inventory_file=release/'release-inventory.csv'
    with inventory_file.open(newline='') as f:inventory={r['FILENAME']:r for r in csv.DictReader(f)}
    names=['Synthoria-NILMTK.h5']+[c[3] for c in CASES]
    inputs={}
    for name in names:
        path=release/name;record=inventory[name]
        assert path.stat().st_size==int(record['SIZE_BYTES']),name
        inputs[name]={'bytes':path.stat().st_size,'sha256_from_release_inventory':record['SHA256']}
    before={name:(release/name).stat().st_mtime_ns for name in names}
    checked=[];series=[]
    with warnings.catch_warnings():
        warnings.simplefilter('ignore',UserWarning)
        warnings.filterwarnings('ignore',message=r"Building \d+ has an empty 'appliances' list\.",
            category=RuntimeWarning,module=r'nilmtk\.metergroup')
        ds=DataSet(str(release/'Synthoria-NILMTK.h5'))
    try:
        ds.set_window(start='2015-01-01 00:00',end='2015-01-01 01:00')
        for building,meter,quantity,name,column in CASES:
            m=ds.buildings[building].elec[meter]
            assert m.metadata['source_column']==column
            data=next(m.load(columns=[(quantity,'active')]))
            energy=quantity=='energy';rows=4 if energy else 60;step=900 if energy else 60
            reference=pd.read_csv(release/name,nrows=rows)
            utc=pd.to_datetime(reference.TIMESTAMP_UTC,unit='s',utc=True)
            assert len(data)==rows and list(data.index.tz_convert('UTC'))==list(utc)
            np.testing.assert_array_equal(reference.TIMESTAMP_UTC,1420099200+np.arange(rows)*step)
            assert set(reference.LOCAL_DATE)=={'2015-01-01'}
            scale=1000 if energy else 1;places=2 if energy else 1
            converted=(data.iloc[:,0]*scale).round(places)
            np.testing.assert_array_equal(converted,reference[column])
            assert m.metadata['unit']==('kWh' if energy else 'W')
            for i,r in reference.iterrows():
                checked.append({'TIMESTAMP_UTC':int(r.TIMESTAMP_UTC),'LOCAL_DATE':r.LOCAL_DATE,
                    'LOCAL_TIME':r.LOCAL_TIME,'SOURCE_FILE':name,'BUILDING':building,'METER':meter,
                    'QUANTITY':quantity,'SOURCE_COLUMN':column,'CSV_VALUE':float(r[column]),
                    'CSV_UNIT':'Wh' if energy else 'W','NILMTK_NATIVE_VALUE':float(data.iloc[i,0]),
                    'NILMTK_NATIVE_UNIT':m.metadata['unit'],'NILMTK_VALUE_IN_CSV_UNITS':float(converted.iloc[i]),
                    'MATCHES_AT_RELEASE_PRECISION':True})
            series.append({'file':name,'building':building,'meter':meter,'column':column,'rows':rows,
                'interval_seconds':step,'quantity':quantity,'timestamps_match':True,
                'all_values_match_at_release_precision':True,'decimal_places':places})
    finally:ds.store.close()
    assert before=={name:(release/name).stat().st_mtime_ns for name in names}
    assert len(checked)==128 and len(series)==4
    output.mkdir(parents=True)
    result=output/'comparison.csv'
    with result.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(checked[0]),lineterminator='\n');writer.writeheader();writer.writerows(checked)
    provenance=HERE/'source-provenance.json'
    report={'status':'passed','scope':'Four series for 2015-01-01 00:00 inclusive to 01:00 exclusive on fixed UTC-08:00; 128 values. No full-history NILMTK readback is performed.',
        'release':str(release),'local_timezone':'Etc/GMT+8','window_start_utc':'2015-01-01T08:00:00Z',
        'window_end_utc_exclusive':'2015-01-01T09:00:00Z','series':series,'values_checked':len(checked),
        'all_checks_pass':True,'script_sha256':sha(Path(__file__)),'source_provenance_sha256':sha(provenance),
        'release_inventory_sha256':sha(inventory_file),'input_identity':inputs,
        'input_identity_scope':'Input sizes checked and expected SHA-256 copied from the release inventory; large input files were not rehashed. Only the stated HDF window and CSV rows were compared.',
        'input_modification_times_unchanged':True,'outputs':{'comparison.csv':sha(result)},
        'runtime':{'python':platform.python_version(),'executable':sys.executable,
            'packages':{n:version(n) for n in ('nilmtk','numpy','pandas','tables','h5py')}}}
    (output/'validation.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'status':'passed','series':4,'values_checked':128,'output':str(output)}))


if __name__=='__main__':main()
