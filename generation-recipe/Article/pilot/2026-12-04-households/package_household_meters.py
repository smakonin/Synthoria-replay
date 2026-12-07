"""Stage and verify residential CSV/NILMTK additions to an existing facility archive."""
import argparse
import json
from pathlib import Path
from production_io import input_csv

import numpy as np
import pandas as pd
from nilmtk import DataSet

MINUTES=1578240
START=pd.Timestamp('2015-01-01T08:00Z')
CHANNELS=('net_meter gross_demand grid_import grid_export fridge freezer washer dryer dishwasher '
          'indoor_lighting outdoor_lighting electronics extra_workstation electric_range private_ev other_plug '
          'primary_heating primary_gas_aux cooling supplemental_boiler_pump supplemental_radiant '
          'supplemental_baseboard electric_fireplace pv_generation battery_charge battery_discharge '
          'appliance_plug_ev_subtotal').split()
W=[c+'_W' for c in CHANNELS]
KWH=[c+'_kWh' for c in CHANNELS]


def close(a,b,tol):
    np.testing.assert_allclose(a,b,atol=tol,rtol=0)


def write_csv(path,idx,values,columns):
    with path.open('w',newline='') as stream:
        for start in range(0,len(idx),24000):
            end=min(len(idx),start+24000)
            seconds=idx[start:end].tz_localize(None).to_numpy(dtype='datetime64[s]')
            utc=np.datetime_as_string(seconds,unit='s',timezone='UTC')
            local=np.char.add(np.char.replace(np.datetime_as_string(seconds-np.timedelta64(8,'h'),unit='s'),'T',' '),'-08:00')
            frame=pd.DataFrame(values[start:end],columns=columns)
            frame.insert(0,'datetime_local',local)
            frame.insert(0,'timestamp_utc',utc)
            frame.to_csv(stream,index=False,header=start==0)



def package(source,folder,archive,i):
    hid=f'SYN-H{i:02d}'
    src=input_csv(source/f'H{i:02d}'/hid/'minute.csv')
    f=pd.read_csv(src)
    if len(f)!=MINUTES:raise ValueError(f'{hid}: incomplete timeline')
    idx=pd.date_range(START,periods=MINUTES,freq='min',name='utc')
    for key in ('timestamp_utc','datetime_local'):
        if not pd.DatetimeIndex(pd.to_datetime(f.pop(key),utc=True)).equals(idx):raise ValueError(key)
    a=f[W].to_numpy()
    if not np.isfinite(a).all() or a[:,1:].min() < -1e-8:raise ValueError(hid)
    close(a[:,4:23].sum(axis=1),f.gross_demand_W,1e-5)
    close(a[:,4:16].sum(axis=1),f.appliance_plug_ev_subtotal_W,1e-5)
    close(f.net_meter_W,f.grid_import_W-f.grid_export_W,2e-6)
    err=(f.gross_demand_W+f.battery_charge_W-f.battery_discharge_W-f.pv_generation_W-f.net_meter_W).abs().max()
    if err>3e-6 or (f.grid_import_W*f.grid_export_W).any():raise ValueError(f'{hid} meter mismatch {err}')
    cap={18:9.6,56:4.8}.get(i,0)
    close(np.diff(f.battery_end_kWh,prepend=.5*cap),(.9*f.battery_charge_W-f.battery_discharge_W/.9)/60000,1.1e-6)
    if not f.battery_end_kWh.between(0,cap).all() or (f.battery_charge_W*f.battery_discharge_W).any():raise ValueError('storage')
    close(f.indoor_C.to_numpy()[1:],f.end_indoor_C.to_numpy()[:-1],1e-6)
    energy=a.reshape(-1,15,len(W)).sum(axis=1)/60000
    folder.mkdir(exist_ok=True,parents=True)
    for is_energy,data,index,cols,b in [(False,a,idx,W,7+i),(True,energy,idx[::15],KWH,63+i)]:
        quantity='energy' if is_energy else 'power'
        filename=hid+('-quarter-hour-energy.csv' if is_energy else '-minute-power.csv')
        write_csv(folder/filename,index,data,cols)
        meta={}
        with pd.HDFStore(archive,'a',complevel=3,complib='zlib') as store:
            zero=f'/building{b}/elec/meter0'
            # Link identical zero channels only after verifying the canonical values.
            canonical=store.get_node(zero)
            can_link=canonical is not None and getattr(canonical._v_attrs,'zero_channel',False)
            for j,col in enumerate(cols,1):
                key=f'/building{b}/elec/meter{j}'
                values=data[:,j-1]
                empty=not values.any()
                if empty and can_link:
                    store._handle.create_hard_link(f'/building{b}/elec',f'meter{j}',zero)
                else:
                    table=pd.DataFrame(values,index=index,columns=pd.MultiIndex.from_tuples([(quantity,'active')],names=['physical_quantity','type']))
                    store.put(key,table,format='table',index=False)
                    if empty and not can_link:
                        zero=key
                        can_link=True
                meta[j]=dict(device_model='energy_900s' if is_energy else 'synthetic_60s',data_location=key,name=col)
                if j==1:meta[j]['site_meter']=True
                else:meta[j]['submeter_of']=1
            store.get_node(f'/building{b}')._v_attrs.metadata=dict(instance=b,original_name=hid+'-'+quantity,elec_meters=meta,appliances=[])
    return dict(home=hid,minutes=len(f),quarters=len(energy),channels=len(W),max_balance_error_W=err,
                gross_kWh=energy[:,1].sum(),import_kWh=energy[:,2].sum(),export_kWh=energy[:,3].sum())


def verify(archive,folder,ids):
    ds=DataSet(str(archive))
    try:
        for i in ids:
            hid=f'SYN-H{i:02d}'
            for b,cols,q,minutes,file in [(7+i,W,'power',1,'minute-power'),(63+i,KWH,'energy',15,'quarter-hour-energy')]:
                csv=pd.read_csv(input_csv(folder/f'{hid}-{file}.csv'),float_precision='round_trip')
                idx=pd.date_range(START,periods=MINUTES//minutes,freq=f'{minutes}min')
                assert pd.DatetimeIndex(pd.to_datetime(csv.timestamp_utc,utc=True)).equals(idx)
                assert pd.DatetimeIndex(pd.to_datetime(csv.datetime_local,utc=True)).equals(idx)
                for j,col in enumerate(cols,1):
                    meter=ds.buildings[b].elec[j]
                    assert meter.metadata['name']==col
                    pos=0
                    for block in meter.load(physical_quantity=q,ac_type='active',chunksize=2000000):
                        stop=pos+len(block)
                        assert block.index.equals(idx[pos:stop])
                        close(block.iloc[:,0],csv[col].iloc[pos:stop],1e-10)
                        pos=stop
                    assert pos==len(idx)
    finally:
        ds.store.close()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('source','stage','base_archive'):p.add_argument(name,type=Path)
    p.add_argument('--home',type=int,required=True)
    p.add_argument('--verify-only',action='store_true')
    args=p.parse_args()
    args.stage.mkdir(exist_ok=True,parents=True)
    archive=args.stage/'synthoria.h5'
    if not archive.exists():
        with pd.HDFStore(args.base_archive,'r') as base, pd.HDFStore(archive,'w') as shard:
            shard.root._v_attrs.metadata=base.root._v_attrs.metadata
    directory=args.stage/'household-electricity'
    if not args.verify_only:
        result=package(args.source,directory,archive,args.home)
        (args.stage/f'H{args.home:02d}-meter.json').write_text(json.dumps(result,indent=2)+'\n')
    verify(archive,directory,[args.home])
    print(f'Verified SYN-H{args.home:02d}',flush=True)
