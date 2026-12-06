"""Build the Dataverse NILMTK meter archive from the approved release CSVs."""
import argparse
import csv
import hashlib
import json
import os
import re
import tempfile
import warnings
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import h5py
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
FILES = Path(os.environ.get('SYNTHORIA_DEPOSIT', ROOT / 'final_final')).resolve()
WORK = Path(os.environ.get('SYNTHORIA_HDF_WORK', ROOT / '.private/deposit-nilmtk')).resolve()
FIRST = 1420099200
MINUTES = 1578240
CLOCK = ['TIMESTAMP_UTC', 'LOCAL_DATE', 'LOCAL_TIME']
SITES = ['gasstation', 'public-ev', 'sawmill']
QUANTITIES = {'W': ('power', 'active'), 'var': ('power', 'reactive'),
              'V': ('voltage', ''), '%': ('state', ''), 'step': ('state', ''),
              'kWh': ('energy', 'active')}
DAYS = np.array(pd.date_range('2015-01-01', periods=1096).strftime('%Y-%m-%d'), dtype=object)
TIMES = np.array([f'{i//60:02}:{i%60:02}:00' for i in range(1440)], dtype=object)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def columns(path):
    with path.open() as stream:
        header = next(csv.reader(stream))
    assert header[:3] == CLOCK and len(set(header)) == len(header)
    return header[3:]


def layout(path):
    """Map released column labels to stable building/meter instances and NILMTK units."""
    name = path.stem
    labels = columns(path)
    result = {}
    if name == 'west-hydro-power':
        for building, prefix in [(120, ''), (121, 'F1_'), (122, 'F2_')]:
            group = [c for c in labels if (c.startswith(prefix) if prefix else not c.startswith(('F1_', 'F2_')))]
            if prefix:
                first = [prefix+'HEAD_ACTIVE_POWER', prefix+'HEAD_REACTIVE_POWER', prefix+'CUSTOMER_ACTIVE_POWER']
                group = first + [c for c in group if c not in first]
            else:
                group = ['STATION_SOURCE_ACTIVE_POWER', 'STATION_SOURCE_REACTIVE_POWER',
                         'STATION_CORE_LOSS_ACTIVE_POWER', 'STATION_WINDING_LOSS_ACTIVE_POWER',
                         'BUS_LN_A', 'BUS_LN_B', 'BUS_LN_C', 'BUS_LL_MIN', 'BUS_LL_MAX',
                         'BUS_VOLTAGE_ON_REFERENCE_BASE', 'STATION_LOADING', 'TAP_POSITION',
                         'TAP_CHANGE', 'TAP_NEXT_CHANGE']
            for i, c in enumerate(group, 1):
                unit = ('V' if c.startswith('BUS_') else 'step' if c.startswith('TAP_') else
                        '%' if c.endswith('_LOADING') else 'var' if c.endswith('REACTIVE_POWER') else 'W')
                result[c] = (building, i, unit)
    elif name == 'west-hydro-meter-voltages':
        ids = [f'SYN-M{i:02}' for i in range(1,57)] + ['SYN-M-MILL01','SYN-M-GAS01','SYN-M-EV01']
        for c in labels:
            meter, kind = c.split('__')
            result[c] = (123 + ids.index(meter), 1+['LN_MIN','LN_MAX','LL_MIN','LL_MAX'].index(kind), 'V')
    else:
        site, quantity = name.rsplit('-', 1)
        energy = quantity == 'energy'
        if site.startswith('house'):
            building = int(site[5:]) + (63 if energy else 7)
            with (FILES/'electricity-channels.csv').open() as stream:
                numbers = {r['CHANNEL_NAME'].upper():int(r['METER_NUMBER']) for r in csv.DictReader(stream)}
        else:
            building = SITES.index(site) + (5 if energy else 1)
            order = labels
            if site == 'gasstation':
                first = ['STATION','REFRIGERATION','OPENING_INCREMENT']
                order = first + [c for c in labels if c not in first]
            numbers = {c:i for i,c in enumerate(order,1)}
        result = {c:(building,numbers[c],'kWh' if energy else 'W') for c in labels}
    assert set(result)==set(labels) and len(set((b,i) for b,i,u in result.values()))==len(labels)
    return result


def value_blocks(path, step):
    offset = 0
    for block in pd.read_csv(path, chunksize=65536, float_precision='round_trip'):
        minutes = (np.arange(len(block), dtype='int64') + offset) * (step//60)
        assert np.array_equal(block.pop('TIMESTAMP_UTC'), FIRST + minutes*60)
        assert np.array_equal(block.pop('LOCAL_DATE'), DAYS[minutes//1440])
        assert np.array_equal(block.pop('LOCAL_TIME'), TIMES[minutes%1440])
        yield offset, block
        offset += len(block)
    assert offset == MINUTES*60//step


def device(unit):
    return {'kWh':'energy_900s','W':'synthetic_60s','V':'grid_voltage','var':'grid_reactive',
            '%':'grid_loading','step':'grid_tap'}[unit]


FREEZER_RIGHTS = {
    'attribution': 'Contains information from the Tracebase dataset, available under the Open Database License (ODbL) 1.0.',
    'source': 'https://github.com/areinhardt/tracebase',
    'database_license': 'https://opendatacommons.org/licenses/odbl/1-0/',
    'contents_license': 'https://opendatacommons.org/licenses/dbcl/1-0/',
    'scope': 'Household FREEZER power and energy series. Synthoria resampled 100 minute-resolution cycles from measured freezer D36601.',
}


FRIDGE_RIGHTS = {
    'attribution': 'Stephen Makonin, Bradley Ellert, Ivan V. Bajić and Fred Popowich (2016). Electricity, water, and natural gas consumption of a residential house in Canada from 2012 to 2014. Scientific Data 3, 160037.',
    'paper': 'https://doi.org/10.1038/sdata.2016.37',
    'source': 'https://doi.org/10.7910/DVN/FIE0S4',
    'license': 'https://creativecommons.org/licenses/by/4.0/',
    'scope': 'Household FRIDGE power and energy. Synthoria resampled complete cycles from the AMPds2 FGE refrigerator meter.',
}


def add_refrigeration_attribution(path):
    with pd.HDFStore(path, 'a') as store:
        attrs = store.root._v_attrs
        attrs.metadata = {**attrs.metadata, 'freezer_rights': FREEZER_RIGHTS, 'fridge_rights': FRIDGE_RIGHTS}
        for building in range(8, 120):
            attrs = store.get_node(f'/building{building}')._v_attrs
            group = attrs.metadata
            for meter in group['elec_meters'].values():
                if meter['source_column'] == 'FREEZER':
                    meter['source_rights'] = FREEZER_RIGHTS
                elif meter['source_column'] == 'FRIDGE':
                    meter['source_rights'] = FRIDGE_RIGHTS
            attrs.metadata = group


def archive_meta():
    devices = {}
    for unit,(quantity,ac) in QUANTITIES.items():
        model = device(unit)
        measurement = {'physical_quantity':quantity}
        if ac:
            measurement['type'] = ac
        step = 900 if unit=='kWh' else 60
        devices[model] = dict(model=model,sample_period=step,max_sample_period=step,measurements=[measurement])
    return dict(name='Synthoria', timezone='Etc/GMT+8', meter_devices=devices,
                description='2015–2017 approved electrical CSV series. Energy is stored in kWh; release CSVs use Wh. Timestamps are UTC.')
    

def build(path):
    plan = layout(path)
    step = 900 if path.stem.endswith('-energy') else 60
    n = MINUTES*60//step
    destination = WORK/(path.stem+'.h5')
    # Use a disk-backed buffer for the wide, 59-meter voltage CSV.
    with tempfile.TemporaryFile(dir=WORK) as temp:
        matrix = np.memmap(temp, mode='w+', shape=(len(plan),n), dtype='float64')
        labels = columns(path)
        for offset, frame in value_blocks(path,step):
            data = frame.to_numpy(dtype='float64')
            assert np.isfinite(data).all()
            matrix[:,offset:offset+len(frame)] = data.T
        index = pd.date_range('2015-01-01T08:00:00Z',periods=n,freq=f'{step}s',name='timestamp_utc')
        groups = defaultdict(dict)
        with pd.HDFStore(destination,mode='w',complevel=1,complib='zlib') as store:
            for j,c in enumerate(labels):
                b,i,unit = plan[c]
                key = f'/building{b}/elec/meter{i}'
                vals = matrix[j]/1000 if unit=='kWh' else matrix[j]
                cols = pd.MultiIndex.from_tuples([QUANTITIES[unit]],names=['physical_quantity','type'])
                store.append(key,pd.DataFrame(vals,index=index,columns=cols),index=False,expectedrows=n)
                meta = dict(name=c.lower()+('_'+unit if unit in ('W','kWh') else ''), data_location=key,
                            source_column=c,unit=unit,device_model=device(unit))
                meta.update({'site_meter':True} if i==1 else {'submeter_of':1})
                groups[b][i] = meta
            for b,meters in groups.items():
                key = f'/building{b}'
                first = meters[1]['source_column']
                label = (first.split('__')[0] if b>=123 else {120:'SUB01',121:'F1',122:'F2'}.get(b,path.stem))
                store.get_node(key)._v_attrs.metadata=dict(instance=b,original_name=label,source_file=path.name,
                                                            elec_meters=meters,appliances=[])
        del matrix
    return path.name


def verify(path):
    from nilmtk import DataSet
    plan = layout(path)
    step = 900 if path.stem.endswith('-energy') else 60
    n = MINUTES*60//step
    labels = columns(path)
    with tempfile.TemporaryFile(dir=WORK) as temp:
        ref = np.memmap(temp, mode='w+', shape=(len(labels),n), dtype='float64')
        for offset,frame in value_blocks(path,step):
            ref[:,offset:offset+len(frame)] = frame[labels].to_numpy().T
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            ds = DataSet(str(WORK/'Synthoria-NILMTK.h5'))
        try:
            for b in {t[0] for t in plan.values()}:
                group = ds.buildings[b]
                assert group.metadata['source_file']==path.name
                assert {m.instance() for m in group.elec.meters}=={i for bb,i,u in plan.values() if bb==b}
            for j,c in enumerate(labels):
                b,i,u = plan[c]
                meter = ds.buildings[b].elec[i]
                assert meter.metadata['source_column']==c and meter.metadata['unit']==u
                pos = 0
                for block in meter.load(columns=[QUANTITIES[u]],chunksize=n+1):
                    end = pos+len(block)
                    idx = pd.date_range(pd.Timestamp(FIRST+pos*step,unit='s',tz='UTC'),periods=len(block),freq=f'{step}s')
                    assert block.index.equals(idx)
                    actual = block[QUANTITIES[u]].to_numpy()
                    expected = ref[j,pos:end]
                    if u=='kWh':
                        assert np.array_equal(np.rint(actual*100000),np.rint(expected*100)), (path,c)
                    else:
                        assert np.array_equal(actual,expected), (path,c)
                    pos=end
                assert pos==n
        finally:
            ds.store.close()
        del ref
    return dict(file=path.name,meters=len(labels),rows=n,values=n*len(labels),sha256=digest(path))


def parallel(fn,paths,workers):
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for i,result in enumerate(pool.map(fn,paths),1):
            print(fn.__name__,i,len(paths),result if isinstance(result,str) else result['file'],flush=True)
            yield result


def supporting_records(archive):
    """Keep approved summaries and electrical registers under an existing building."""
    groups = {
        2: ['public-ev-sessions.csv'],
        3: ['sawmill-operating-calendar.csv', 'sawmill-load-connections.csv'],
        8: ['electricity-channels.csv', 'electricity-rates.csv', 'household-electricity-daily.csv',
            'household-electricity-bills.csv', 'household-lighting-fixtures.csv',
            'household-battery-systems.csv', 'household-solar-systems.csv',
            'household-ev-specifications.csv', 'household-meter-validation.csv',
            'appliance-cycle-validation.csv', 'solar-snow-validation.csv'],
        120: [p.name for p in sorted(FILES.glob('west-hydro-*.csv'))
              if p.name not in ('west-hydro-power.csv','west-hydro-meter-voltages.csv')]
    }
    records = {}
    with h5py.File(archive,'r+') as store:
        for b,names in groups.items():
            group = store[f'building{b}'].require_group('release_records')
            for name in names:
                data = (FILES/name).read_bytes()
                if name not in group:
                    item = group.create_dataset(name,data=np.frombuffer(data,dtype='uint8'),compression='gzip')
                    item.attrs['source_file'] = name
                assert group[name][:].tobytes()==data
                records[name] = hashlib.sha256(data).hexdigest()
    with (FILES/'west-hydro-feeder-customers.csv').open() as stream:
        customers = {r['ELECTRIC_METER_ID']:r for r in csv.DictReader(stream)}
    with pd.HDFStore(archive, 'a') as store:
        for b in range(1,182):
            if b == 4:
                continue
            attrs = store.get_node(f'/building{b}')._v_attrs
            group = attrs.metadata
            if 8 <= b <= 119:
                home = b-7 if b<=63 else b-63
                group['original_name'] = f'SYN-H{home:02}-' + ('power' if b<=63 else 'energy')
                meter_id = f'SYN-M{home:02}'
            elif b >= 123:
                meter_id = group['original_name']
            elif b in (1,2,3,5,6,7):
                site = b if b<=3 else b-4
                meter_id = ['SYN-M-GAS01','SYN-M-EV01','SYN-M-MILL01'][site-1]
            else:
                continue
            customer = customers[meter_id]
            group.update(meter_id=meter_id,customer_id=customer['CUSTOMER_ID'],feeder_id=customer['FEEDER_ID'])
            attrs.metadata = group
    return records


def main():
    arg=argparse.ArgumentParser(description=__doc__)
    arg.add_argument('--workers',type=int,default=3)
    arg.add_argument('--verify-only',action='store_true')
    args=arg.parse_args()
    WORK.mkdir(parents=True,exist_ok=True)
    sites = [f'house{i:02}' for i in range(1,57)] + SITES
    paths=[FILES/f'{site}-{q}.csv' for site in sites for q in ['power','energy']]
    paths += [FILES/'west-hydro-power.csv',FILES/'west-hydro-meter-voltages.csv']
    archive=WORK/'Synthoria-NILMTK.h5'
    if not args.verify_only:
        list(parallel(build,paths,args.workers))
        with h5py.File(archive,'w') as out:
            for path in paths:
                with h5py.File(WORK/(path.stem+'.h5')) as shard:
                    for group in shard:
                        shard.copy(group,out)
        with pd.HDFStore(archive,'a') as store:
            store.root._v_attrs.metadata=archive_meta()
    with h5py.File(archive) as store:
        assert set(store)=={f'building{i}' for i in range(1,182) if i!=4}
    add_refrigeration_attribution(archive)
    records=supporting_records(archive)
    reports=list(parallel(verify,paths,args.workers))
    result=dict(method='NILMTK ElecMeter.load: all samples and UTC timestamps checked against approved release CSVs; kWh compared to hundredths of Wh.',buildings=180,
                series=sum(r['meters'] for r in reports),values=sum(r['values'] for r in reports),files=reports,supporting_csv_sha256=records,sha256=digest(archive))
    (WORK/'verified.json').write_text(json.dumps(result,indent=2)+'\n')
    print('VERIFIED',result['series'],result['values'],result['sha256'],flush=True)

if __name__=='__main__':
    main()
