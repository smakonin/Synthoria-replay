"""Approved-routine-constrained pilot appliance requests and native HLST adapter.

Cycle frequencies are explicit pilot assumptions, not workbook assignments.
The reference bank fixes request indices and washer-to-dryer completion times
across all bank families. Native raw_blocks code is used without global edits.
"""
from pathlib import Path
from types import SimpleNamespace,FunctionType
from collections import Counter
from datetime import timezone,timedelta
import hashlib,importlib.util,json,math,sys
import numpy as np
import pandas as pd

HERE=Path(__file__).resolve().parent
NAMES=['washer','dryer','dishwasher']
LOCAL=timezone(timedelta(hours=-8))
PRIOR=HERE/'code/synth_gen_tool'


def _load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module


HLST=_load('_synthoria_frozen_hlst',PRIOR/'household.py')
EVENTS=_load('_synthoria_frozen_events',PRIOR/'events.py')


def _rng(*parts):
    return np.random.default_rng(int.from_bytes(hashlib.sha256('|'.join(map(str,parts)).encode()).digest()[:8],'little'))


def plan(home_record,timesUTC,states,seed,reference_bank,request_minutes=None):
    """Return placed and explicitly unplaceable request dicts.

    Initial washer/DW requests occur only before request_minutes; paired dryer
    may start during followthrough. Starts require an adult home and awake;
    operation may subsequently continue unattended. Non-Monday partial weeks
    retain their canonical seeded weekly dates without making up omitted days.
    """
    v=home_record.get('values',home_record)
    home=v['Synthoria home ID'];t=pd.DatetimeIndex(pd.to_datetime(timesUTC,utc=True))
    if not len(t):return []
    assert np.all(np.diff(t.asi8)==60000000000)
    local=t.tz_convert(LOCAL);n=len(t);request_minutes=n if request_minutes is None else int(request_minutes)
    assert 0<=request_minutes<=n
    if not request_minutes:return []
    awake=np.asarray(states['adults_awake'])>0
    assert len(awake)==n
    awake_positions=np.flatnonzero(awake)
    clock_minutes=local.hour*60+local.minute
    def awake_on(date,limit):
        a=int(t.searchsorted(date.tz_convert('UTC')))
        b=min(limit,int(t.searchsorted((date+pd.Timedelta(days=1)).tz_convert('UTC'))))
        return awake_positions[np.searchsorted(awake_positions,a):np.searchsorted(awake_positions,b)]
    residents=int(v['Adults'])+int(v['Children'])
    laundry=max(1,math.ceil(.75*residents))
    dishwasher=min(7,math.ceil(1.5*residents)) if v['Dishwasher']=='Yes' else 0
    start=t[0];first=local[0].normalize();last=local[request_minutes-1].normalize()
    monday=first-pd.Timedelta(days=first.weekday())
    occupied={k:[] for k in NAMES};result=[]

    def place(channel,event_id,index,candidates,partner=None):
        wave=reference_bank[channel][index];length=len(wave)
        for minute in candidates:
            minute=int(minute);a=minute*60;b=a+length
            if minute<0 or minute>=n or b>n*60 or not awake[minute]:continue
            if any(a<end and b>begin for begin,end in occupied[channel]):continue
            occupied[channel].append((a,b))
            row=dict(channel=channel,event_id=event_id,start_s=a,source_index=index,
                partner_event_id=partner,status='placed',reference_wave_seconds=length)
            result.append(row);return row
        row=dict(channel=channel,event_id=event_id,start_s=None,source_index=index,
            partner_event_id=partner,status='unplaceable',reference_wave_seconds=length,
            reason='No adult-awake nonoverlapping start with full reference-wave followthrough')
        result.append(row);return row

    while monday<=last:
        week=monday.date().isoformat()
        draw=_rng(seed,home,week,'laundry-days')
        days=sorted(int(x) for x in draw.choice(7,size=min(7,laundry),replace=False))
        for sequence,day in enumerate(days):
            date=monday+pd.Timedelta(days=day)
            if date<first or date>last:continue
            identifier=f'{home}-{week}-laundry{sequence+1}'
            index=int(_rng(seed,identifier,'washer').integers(len(reference_bank['washer'])))
            di=int(_rng(seed,identifier,'dryer').integers(len(reference_bank['dryer'])))
            ix=awake_on(date,request_minutes)
            preferred=ix[(local[ix].hour>=9)&(local[ix].hour<20)]
            target=int(_rng(seed,identifier,'start').integers(9*60,20*60))
            def ordered(values):
                mins=local[values].hour*60+local[values].minute
                return values[np.argsort(np.abs(np.asarray(mins)-target),kind='stable')]
            candidates=np.r_[ordered(preferred),ordered(ix[~np.isin(ix,preferred)])]
            washer=place('washer',identifier+'-washer',index,candidates,identifier+'-dryer')
            if washer['status']=='placed':
                # Keep one feasible transfer time for short reference cycles
                # and the2176-second alternative bank windows alike.
                earliest=math.ceil((washer['start_s']+max(2176,washer['reference_wave_seconds'])+300)/60)
                dryer_candidates=awake_positions[np.searchsorted(awake_positions,earliest):]
                place('dryer',identifier+'-dryer',di,dryer_candidates,washer['event_id'])
            else:
                result.append(dict(channel='dryer',event_id=identifier+'-dryer',start_s=None,
                    source_index=di,partner_event_id=washer['event_id'],status='unplaceable',
                    reference_wave_seconds=len(reference_bank['dryer'][di]),reason='Partner washer unplaceable'))
        days=sorted(int(x) for x in _rng(seed,home,week,'dishwasher-days').choice(7,size=dishwasher,replace=False))
        for sequence,day in enumerate(days):
            date=monday+pd.Timedelta(days=day)
            if date<first or date>last:continue
            identifier=f'{home}-{week}-dishwasher{sequence+1}'
            index=int(_rng(seed,identifier,'wave').integers(len(reference_bank['dishwasher'])))
            clock=clock_minutes
            ix=awake_on(date,request_minutes)
            ix=ix[(clock[ix]>=19*60)&(clock[ix]<=22*60+30)]
            target=int(_rng(seed,identifier,'start').integers(19*60,22*60+31))
            ix=ix[np.argsort(np.abs(np.asarray(clock[ix])-target),kind='stable')]
            place('dishwasher',identifier,index,ix)
        monday+=pd.Timedelta(days=7)
    return sorted(result,key=lambda r:(r['start_s'] is None,r['start_s'] if r['start_s'] is not None else 0,r['channel']))


def _placed(requests):return [r for r in requests if r.get('status','placed')=='placed' and r['start_s'] is not None]


def manual_render(requests,bank,times):
    """Fast guide-free minute placement integrating exact1Hz waveform energy."""
    n=len(times);power=np.zeros((n,3),float)
    for row in _placed(requests):
        wave=np.asarray(bank[row['channel']][row['source_index']],dtype=float)
        start=int(row['start_s']);end=min(n*60,start+len(wave))
        if start>=end or end<=0:continue
        a=max(0,start//60);b=min(n,(end+59)//60)
        boundaries=np.clip(np.arange(a,b+1)*60-start,0,len(wave))
        cumulative=np.r_[0,np.cumsum(wave,dtype=float)]
        power[a:b,NAMES.index(row['channel'])]+=np.diff(cumulative[boundaries])/60
    return power


class _Tape:
    def __init__(self,rows,bank):self.rows=rows;self.bank=bank;self.cursor=0
    def __len__(self):return 1
    def __getitem__(self,ignored):
        row=self.rows[self.cursor];self.cursor+=1
        return self.bank[row['source_index']]


class _Audit(EVENTS.EventAudit):
    def __init__(self,*a):super().__init__(*a);self.records=[]
    def finish(self,name):self.records.append(self.pending[name].copy());super().finish(name)
    def withhold(self,name,start):
        self.records.append(dict(channel=name,event_id=f"{name}-{self.summary[name]['events']+1}",start_s=start,status='withheld'))
        super().withhold(name,start)


def render(requests,bank,times,mode,guide_kwh=None,ledger_path=None):
    """Use unchanged HLST allocation at1Hz, then aggregate to minute means.

    power_W contains washer,dryer,dishwasher columns. Finite guidance covers
    only their caller-defined residual envelope; thermal/other loads are
    excluded. Guide-free background is zero for caller-supplied calibration.
    """
    t=pd.DatetimeIndex(pd.to_datetime(times,utc=True));n=len(t);total=n*60
    if not n:return dict(power_W=np.empty((0,3)),background_W=np.empty(0),eventsummary={},events=[])
    assert np.all(np.diff(t.asi8)==60000000000)
    if mode not in ['guided','guide_free','free']:raise ValueError('mode must be guided or guide_free')
    guided=mode=='guided'
    if guided:
        guide=np.asarray(guide_kwh,dtype=float)
        if n%60 or guide.shape!=(n//60,) or not np.isfinite(guide).all() or (guide<0).any():
            raise ValueError('Guided runs require whole hours and one finite nonnegativekWh value per hour')
        cadence=3600;budget=guide*3600000
    else:cadence=total;budget=np.array([np.inf])
    by={name:sorted([r for r in _placed(requests) if r['channel']==name],key=lambda r:r['start_s']) for name in NAMES}
    adapted={name:_Tape(by[name],bank[name]) for name in NAMES}
    for name in NAMES:
        end=-1
        for row in by[name]:
            assert row['start_s']>=end,'Overlapping requests for same appliance'
            end=row['start_s']+len(bank[name][row['source_index']])
    args=SimpleNamespace(cycles={},laundry_weeks=[{}],routine='profile',utc_offset=-8,
        thermal=None,priority='fixed',lost_seconds=Counter(),dryer_audit=None)
    args.event_audit=_Audit(None,cadence,total)
    # Function clone preserves native bytecode while keeping plan injection
    # isolated from module globals and other simultaneous render calls.
    globals_copy=dict(HLST.raw_blocks.__globals__)
    globals_copy['laundry_starts']=lambda *a,**k:{name:[r['start_s'] for r in by[name]] for name in NAMES}
    kernel=FunctionType(HLST.raw_blocks.__code__,globals_copy,HLST.raw_blocks.__name__,HLST.raw_blocks.__defaults__,HLST.raw_blocks.__closure__)
    chunks=[];background=[];interrupted=set()
    for offset,block in kernel(adapted,NAMES,7,total,cadence,budget,None,t[0],args,interrupted):
        chunks.append(block.reshape(-1,60,3).mean(axis=1))
        if guided:
            ids=(offset+np.arange(len(block)))//3600
            background.append((budget[ids]/3600).reshape(-1,60).mean(axis=1))
    summary=args.event_audit.close();events=[];counts=Counter()
    for event in args.event_audit.records:
        name=event['channel'];request=by[name][counts[name]];counts[name]+=1
        assert event['start_s']==request['start_s'],'Native request drift'
        event.update(event_id=request['event_id'],source_index=request['source_index'],partner_event_id=request.get('partner_event_id'))
        events.append(event)
    assert all(counts[name]==len(by[name]) for name in NAMES)
    for row in requests:
        if row.get('status')=='unplaceable':events.append(dict(row))
    if ledger_path:
        frame=pd.DataFrame(events) if events else pd.DataFrame(columns=[*EVENTS.EventAudit.fields,'source_index','partner_event_id'])
        stamp=[t[0]+pd.Timedelta(seconds=row['start_s']) if row.get('start_s') is not None else pd.NaT for row in events]
        utc=pd.DatetimeIndex(stamp)
        frame.insert(0,'datetime_local',[x.tz_convert(LOCAL).strftime('%Y-%m-%d %H:%M:%S-08:00') if not pd.isna(x) else '' for x in utc])
        frame.insert(0,'timestamp_utc',[x.strftime('%Y-%m-%dT%H:%M:%SZ') if not pd.isna(x) else '' for x in utc])
        path=Path(ledger_path);path.parent.mkdir(parents=True,exist_ok=True);frame.to_csv(path,index=False)
    return dict(power_W=np.concatenate(chunks),background_W=np.concatenate(background) if guided else np.zeros(n),
        eventsummary=summary,events=events,unplaceable=sum(r.get('status')=='unplaceable' for r in requests),
        curtailed_intervals=len(interrupted))
