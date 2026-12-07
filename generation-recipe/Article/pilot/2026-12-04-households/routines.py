"""Minute resident states from frozen approved workbook routines.

Adult IDs and absence intervals are supplied by the workbook. Child IDs are
stable pilot labels only, school-age first then preschool; the workbook has
counts and group absences but no individual child roster. No workbook writes.
"""
from pathlib import Path
from datetime import datetime, date, timedelta, timezone
import hashlib
import json
import re
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parent
DATA=json.loads((ROOT/'inputs-audit-households.json').read_text())
LOCAL=timezone(timedelta(hours=-8))
SLEEP={'adult':('22:30','06:30'),'school_age':('21:00','07:00'),'preschool':('19:30','06:30')}
CALENDAR=DATA['school_calendar']


def _minutes(text):
    a,b=map(int,text.split(':'));return a*60+b


def intervals(text):
    if not text or text in ['All home','None','No paid hours']:return []
    return [(_minutes(a),_minutes(b)) for a,b in re.findall(r'(\d\d:\d\d)\s*[–−-]\s*(\d\d:\d\d)',text)]


def _groups(text):
    result=[]
    for line in (text or '').splitlines():
        m=re.match(r'^\s*([\dAC+]+)\s+',line)
        if not m:continue
        count={kind:sum(int(n) for n in re.findall(r'(\d+)'+kind,m[1])) for kind in ['A','C']}
        result.append(dict(adults=count['A'],children=count['C'],intervals=intervals(line)))
    return result


def day_class(day):
    values=[r['values'] for r in CALENDAR if r['values']['First date'][:10]<=day.isoformat()<=r['values']['Last date'][:10]]
    classes={v['Weekday classification'] for v in values}
    if day.weekday()>=5 or 'Observed holiday' in classes:return 'weekend'
    for key,label in [('Early dismissal','early'),('School closure','closure'),('Summer break','summer')]:
        if key in classes:return label
    return 'weekday'


def _absence(home,person,day):
    classification=day_class(day)
    weekend=classification=='weekend'
    if person['group']=='adult':
        return intervals(person['row']['Weekend periods away' if weekend else 'Weekday periods away'])
    v=home['values'];school=home.get('school_record')
    if weekend:text=v['Weekend occupancy']
    elif classification in ['early','closure','summer'] and school:
        text=school['values'][{'early':'Early dismissal weekday','closure':'School closure weekday','summer':'Summer weekday'}[classification]]
    else:text=v['Weekday occupancy']
    # Preserve the original group expansion, then resolve the two approved
    # mixed-age homes using their explicit preschool schedule. Child IDs remain
    # school-age first; text-row order is not an age assignment.
    groups=sorted([g for g in _groups(text) if g['children']],key=lambda g:g['adults']>0)
    selected=[]
    for g in groups:selected.extend([g['intervals']]*g['children'])
    assert len(selected)==v['Children'],(v['Synthoria home ID'],day,classification,'child grouping')
    if v['Synthoria home ID'] in ('SYN-H14','SYN-H44') and not weekend:
        preschool=intervals(school['values']['Preschool weekday away'])
        school_count=school['values']['School-age children']
        preschool_groups=[x for x in selected if x==preschool]
        school_groups=[x for x in selected if x!=preschool]
        assert len(preschool_groups)==v['Children']-school_count,(v['Synthoria home ID'],classification,'preschool grouping')
        assert len(school_groups)==school_count,(v['Synthoria home ID'],classification,'school-age grouping')
        selected=school_groups+preschool_groups
    return selected[person['child_index']]


def _people(home):
    people=[dict(id=r['values']['Adult ID'],group='adult',row=r['values']) for r in home['adult_records']]
    n=home['values']['Children']
    ns=home['school_record']['values']['School-age children'] if home['school_record'] else 0
    for i in range(n):people.append(dict(id=f"{home['values']['Synthoria home ID']}-C{i+1:02}",
        group='school_age' if i<ns else 'preschool',child_index=i))
    return people


def _sleep_window(home,person,bed_day,seed):
    bedtime,waketime=SLEEP[person['group']]
    raw=hashlib.sha256(f"{seed}|{person['id']}|{bed_day.isoformat()}".encode()).digest()
    offset=int(np.random.default_rng(int.from_bytes(raw[:8],'little')).integers(-15,16))
    midnight=pd.Timestamp(bed_day,tz=LOCAL)
    nominal_bed=midnight+pd.Timedelta(minutes=_minutes(bedtime)+offset)
    nominal_wake=midnight+pd.Timedelta(days=1,minutes=_minutes(waketime)+offset)
    duration=nominal_wake-nominal_bed
    today=_absence(home,person,bed_day)
    # Require30awake minutes after the day's last return, including evenings.
    earliest_bed=midnight+pd.Timedelta(minutes=max((b for _,b in today),default=0)+30)
    bed=max(nominal_bed,earliest_bed);wake=bed+duration
    tomorrow=_absence(home,person,bed_day+timedelta(days=1))
    if tomorrow:
        deadline=midnight+pd.Timedelta(days=1,minutes=min(a for a,_ in tomorrow)-30)
        if wake>deadline:
            bed=max(earliest_bed,bed-(wake-deadline));wake=deadline
    assert wake>bed,(person['id'],bed_day,'infeasible sleep')
    return bed,wake


def resident_states(home_id,timesUTC,seed=20261204):
    """Return minute arrays total,awake,asleep,adults_home,children_home,
    adults_awake, children_awake and boolean morning_window_close for one
    of the6frozen pilot homes. Closure occurs exactly at the first adult's
    adjusted wake minute each local day, provided that adult is at home.
    All intervals are half-open. UTC-aware or parseableUTC inputs accepted.
    """
    home=DATA['homes'][home_id]
    times=pd.DatetimeIndex(pd.to_datetime(timesUTC,utc=True));local=times.tz_convert(LOCAL)
    result={k:np.zeros(len(times),dtype=np.int16) for k in ['total','awake','asleep','adults_home','children_home','adults_awake','children_awake']}
    result['morning_window_close']=np.zeros(len(times),dtype=bool)
    if not len(times):return result
    days=[v.date() for v in pd.date_range(local.min().normalize()-pd.Timedelta(days=1),
        local.max().normalize()+pd.Timedelta(days=1),freq='D')]
    def assign(array,lo,hi,value):
        if local.is_monotonic_increasing:
            a=local.searchsorted(lo,side='left');b=local.searchsorted(hi,side='left')
            array[a:b]=value
        else:array[(local>=lo)&(local<hi)]=value
    adult_wakes={}
    for person in _people(home):
        present=np.ones(len(times),dtype=bool);sleeping=np.zeros(len(times),dtype=bool)
        for day in days:
            midnight=pd.Timestamp(day,tz=LOCAL)
            for a,b in _absence(home,person,day):
                lo=midnight+pd.Timedelta(minutes=a);hi=midnight+pd.Timedelta(minutes=b)
                if b<a:hi+=pd.Timedelta(days=1)
                assign(present,lo,hi,False)
            lo,hi=_sleep_window(home,person,day,seed)
            assign(sleeping,lo,hi,True)
            if person['group']=='adult':
                minute=hi.hour*60+hi.minute
                at_home=not any(a<=minute<b for a,b in _absence(home,person,hi.date()))
                if at_home:adult_wakes[hi.date()]=min(adult_wakes.get(hi.date(),hi),hi)
            if person['group']=='preschool':
                assign(sleeping,midnight+pd.Timedelta(hours=13),midnight+pd.Timedelta(hours=14),True)
        sleeping&=present;awake=present&~sleeping
        result['total']+=present;result['asleep']+=sleeping;result['awake']+=awake
        group='adults' if person['group']=='adult' else 'children'
        result[group+'_home']+=present;result[group+'_awake']+=awake
    for wake in adult_wakes.values():
        assign(result['morning_window_close'],wake,wake+pd.Timedelta(minutes=1),True)
    assert not np.any(result['morning_window_close']&(result['adults_awake']==0))
    assert np.array_equal(result['total'],result['awake']+result['asleep'])
    assert np.array_equal(result['total'],result['adults_home']+result['children_home'])
    return result
