"""Resident, meal, room-light and personal electronics schedules."""
from datetime import timedelta
import re
import numpy as np
import pandas as pd
from appliance_schedule import _rng
from routines import _people, _absence, _sleep_window, day_class, LOCAL
from production_travel import illnesses, paid_shift, feasible_start, city_trip, CAPTURES

MIN = np.arange(1440)


def resident_days(record, days, seed):
    people = _people(record)
    values = record['values']
    hid = values['Synthoria home ID']
    present = np.ones((len(people), len(days)*1440), dtype=bool)
    sleeping = np.zeros_like(present)
    trips = []
    work = np.zeros_like(present)
    driver = next((j for j,p in enumerate(people) if p['id']==values.get('Primary EV driver (resident ID)')), None)
    for d,day in enumerate(days):
        offset = d*1440
        sl = slice(offset,offset+1440)
        medical = []
        for j,p in enumerate(people):
            illness = illnesses(p['id'], day.year, seed)
            absences = [] if day in illness else _absence(record,p,day)
            for a,b in absences:
                present[j,offset+a:offset+b]=False
            if day in illness and illness[day]:
                medical.append(j)
            midnight = pd.Timestamp(day,tz=LOCAL)
            for bed_day in (day-timedelta(days=1),day):
                lo,hi = _sleep_window(record,p,bed_day,seed)
                a,b = [int(np.clip((x-midnight).total_seconds()/60,0,1440)) for x in (lo,hi)]
                sleeping[j,offset+a:offset+b]=True
            if p['group']=='preschool':
                sleeping[j,offset+780:offset+840]=True
            if p['group']!='adult' or day in illness:
                continue
            if day.weekday()<5 and day_class(day)=='weekend':
                continue
            for start,end in paid_shift(p['row'],day.weekday()):
                work[j,offset+start:offset+end]=True
                if j==driver:
                    span=next(((a,b) for a,b in absences if a<=start and b>=end),None)
                    if span is None:
                        raise ValueError(f'{hid} shift outside driver absence on {day}')
                    km=values['Primary EV driver one-way on-site commute (km)']
                    trips.append(dict(kind='commute',start=offset+span[0],end=offset+span[1],legs=[km,km]))
        for j in medical:
            # Medical visits for children use an available adult. Vehicle only if
            # its assigned driver takes part; other outings use other transport.
            escort = j if people[j]['group']=='adult' else None
            choices = [escort] if escort is not None else [k for k,p in enumerate(people) if p['group']=='adult']
            for k in choices:
                available=present[j,sl]&present[k,sl]&~work[k,sl]&~sleeping[k,sl]
                a=feasible_start(available,150)
                if a is not None:
                    present[[j,k],offset+a:offset+a+150]=False
                    if driver in (j,k):
                        trips.append(dict(kind='medical',start=offset+a,end=offset+a+150,legs=[29,2,29]))
                    break
            else:
                # Alternate transport/escort outside household when no resident adult can drive.
                a=feasible_start(present[j,sl],150)
                if a is None:raise ValueError(f'No medical slot: {hid} {day}')
                present[j,offset+a:offset+a+150]=False
    if hid in CAPTURES:
        mondays=sorted({day-timedelta(days=day.weekday()) for day in days})
        for monday in mondays:
            for anchor in (monday,monday+timedelta(days=5)):
                choices,km=city_trip(anchor,hid,seed)
                for weekday in choices:
                    d=(monday+timedelta(days=int(weekday))-days[0]).days
                    if not 0<=d<len(days):continue
                    offset=d*1440
                    sl=slice(offset,offset+1440)
                    allowed=present[driver,sl]&~sleeping[driver,sl]&~work[driver,sl]&(MIN>=480)&(MIN<1260)
                    a=feasible_start(allowed,120)
                    if a is None:continue
                    present[driver,offset+a:offset+a+120]=False
                    trips.append(dict(kind='city',start=offset+a,end=offset+a+120,legs=[km/2,km/2]))
                    break
    return people,present,present&~sleeping,work,trips


def meal_schedule(hid,days,awake,seed):
    events=[]
    for i,day in enumerate(days):
        off=i*1440
        mask=awake[:,off:off+1440]
        rng=_rng(seed,hid,day,'meals')
        for meal,usual in [('breakfast',None),('lunch',int(rng.integers(720,781))),('dinner',int(rng.integers(1050,1111)))]:
            groups=[]
            for j,available in enumerate(mask):
                options=np.flatnonzero(available)
                if meal=='breakfast':
                    options=options[(options>=240)&(options<720)]
                elif meal=='lunch':
                    options=options[(options>=630)&(options<=930)]
                else:
                    options=options[(options>=930)&(options<=1320)]
                if not len(options):continue
                target=(options[0]+int(rng.integers(0,31))) if meal=='breakfast' else usual
                time=int(options[np.argmin(abs(options-target))])
                for group in groups:
                    if abs(group[0]-time)<=30 and available[group[0]]:
                        group[1].append(j)
                        break
                else:groups.append([time,[j]])
            reserved = np.zeros(1440, dtype=bool)
            for time, members in groups:
                # A shared sit-down needs all eaters present and awake for at
                # least five minutes. One cook must be available throughout prep.
                pending = [members]
                while pending:
                    diners = pending.pop(0)
                    if meal == 'breakfast':
                        duration, earliest, latest = 10, 240, 720
                    elif meal == 'lunch':
                        duration = int(np.clip(12 + len(diners) + rng.integers(-3, 5), 10, 20))
                        earliest, latest = 630, 930
                    else:
                        duration = int(np.clip(33 + 2*(len(diners)-1) + rng.integers(-3, 6), 30, 45))
                        earliest, latest = 930, 1435
                    together = mask[diners].all(axis=0)
                    meal_times = np.arange(earliest, latest+1)
                    cumulative = np.r_[0, together.cumsum()]
                    meal_times = meal_times[cumulative[meal_times+5]-cumulative[meal_times] == 5]
                    best = None
                    for cook in diners:
                        free = np.r_[0, (mask[cook] & ~reserved).cumsum()]
                        choices = meal_times[free[meal_times]-free[meal_times-duration] == duration]
                        if choices.size:
                            sit = int(choices[np.argmin(abs(choices-time))])
                            candidate = (abs(sit-time), sit, cook)
                            if best is None or candidate < best:
                                best = candidate
                    if best is None:
                        if len(diners)>1:
                            pending += [[person] for person in diners]
                        continue
                    _,sit,cook = best
                    reserved[sit-duration:sit] = True
                    events.append(dict(kind=meal,start=off+sit-duration,end=off+sit,cook=cook,
                                       eaters=len(diners),residents=diners,range_on=meal=='dinner'))
    # Seed one range meal in each consecutive group of three, separately by
    # home and meal. Residual group uses the same three-position draw.
    for kind in ('breakfast','lunch'):
        subset=sorted((e for e in events if e['kind']==kind),key=lambda e:e['start'])
        for i in range(0,len(subset),3):
            position=int(_rng(seed,hid,kind,i//3).integers(3))
            if i+position<len(subset):subset[i+position]['range_on']=True
    return events


def light_and_devices(home, fixtures, times, people,present,awake,work,trips,meals,seed,controls=None):
    from composite_inputs import solar
    hid=home['Synthoria home ID']
    local=times.tz_convert(LOCAL)
    from production_sky import sunlight_and_cloud
    up,sky=sunlight_and_cloud(times,seed)
    night=up<=0
    dim=np.maximum(up,0)*2000*sky <100
    indoor=[r for r in fixtures if r['location']=='indoor']
    names=[r['room_or_zone'] for r in indoor]
    bedroom=[i for i,k in enumerate(names) if k.startswith('Bedroom')]
    kitchen=names.index('Kitchen 1')
    room=np.full(awake.shape,-1,dtype=np.int16)
    for j,p in enumerate(people):
        rng=_rng(seed,hid,p['id'],'rooms')
        weights=np.array([6 if k.startswith('Living') else 3 if k.startswith(('Bedroom','Kitchen','Family')) else 1 for k in names])
        chosen=np.repeat(rng.choice(len(names),size=(len(times)+14)//15,p=weights/weights.sum()),15)[:len(times)]
        room[j]=np.where(awake[j],chosen,np.where(present[j],bedroom[j%len(bedroom)],-1))
    for e in meals:
        room[e['cook'],e['start']:e['end']]=kitchen
    if controls is not None:
        controls['present'] = present.sum(axis=0)
        controls['sky'] = sky
        for name in ('Living room 1','Family room 1','Bedroom 1'):
            controls[name] = ((room==names.index(name)) & awake).any(axis=0) if name in names else np.zeros(len(times), bool)
        wakes = np.zeros(len(times), bool)
        for j,person in enumerate(people):
            if person['group']=='adult':
                wakes[1:] |= present[j,1:] & present[j,:-1] & awake[j,1:] & ~awake[j,:-1]
        morning = wakes.reshape(-1,1440)
        first = morning.any(axis=1)
        controls['wake'] = np.zeros_like(morning)
        controls['wake'][first,morning[first].argmax(axis=1)] = True
        controls['wake'] = controls['wake'].ravel()
    light=np.zeros(len(times));out=np.zeros(len(times));idx=np.arange(len(times))
    for i,r in enumerate(indoor):
        occupied=(room==i).any(axis=0)
        demand=((room==i)&awake).any(axis=0)&dim
        # Last qualifying on-minute stays latched while occupied and dim;
        # five complete vacant minutes elapse before the next minute is off.
        prev=np.maximum.accumulate(np.where(occupied,idx,-999))
        on=np.maximum.accumulate(np.where(demand,idx,-999))
        off=np.maximum.accumulate(np.where((occupied&~demand)|(idx-prev>5),idx,-998))
        bulbs=_rng(seed,hid,names[i],'watts').integers(60,101,size=int(r['incandescent']))
        light+=(on>off)*(sum(bulbs)+10*int(r['led']))
    external={r['room_or_zone']:int(r['outdoor_watts_per_lamp']) for r in fixtures if r['location']=='outdoor'}
    for front in ('Unit entrance','Front entrance'):
        if front in external:out+=external[front]*(night&awake.any(axis=0))
    entrances=[k for k in external if k not in ('Unit entrance','Front entrance')]
    pulses={k:np.zeros(len(times),bool) for k in entrances}
    for j,p in enumerate(people):
        rng=_rng(seed,hid,p['id'],'routes')
        for i in np.flatnonzero(np.diff(present[j].astype(int)))+1:
            if not night[i]:continue
            if 'Rear entrance' in pulses and rng.random()<.35:
                pulses['Rear entrance'][i]=True
                if 'Side path' in pulses:pulses['Side path'][i]=True
            if 'Garage exterior' in pulses and rng.random()<.25:pulses['Garage exterior'][i]=True
    if 'Garage exterior' in pulses:
        for t in trips:
            for i in (t['start'],t['end']):
                if i<len(times) and night[i]:pulses['Garage exterior'][i]=True
    for k,events in pulses.items():
        last=np.maximum.accumulate(np.where(events,idx,-999))
        out+=external[k]*(night&(idx-last<5))
    minute=local.hour.to_numpy()*60+local.minute.to_numpy()
    weekday=local.dayofweek.to_numpy()
    electronics=8+80*((minute>=1080)&(minute<1320)&awake.any(axis=0))
    workstation=np.zeros(len(times))
    for j,p in enumerate(people):
        if p.get('row',{}).get('Usual workplace')=='At home':
            electronics+=140*(work[j]&awake[j])
        if p['id']=='SYN-H08-A01':
            special=(np.isin(weekday,[1,3])&(minute>=1290))|(np.isin(weekday,[2,4])&(minute<30))|((weekday==5)&(minute>=1290)&(minute<1410))
            # Explicit late-night work overrides ordinary bedtime while at home.
            workstation=140*(special&present[j]&~work[j])
    return light,out,electronics,workstation
