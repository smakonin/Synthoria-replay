"""Whole appliance cycles, paired laundry events and after-dinner dishwashing."""
from collections import defaultdict
from datetime import timedelta
import math

import numpy as np
from appliance_schedule import _rng


def plan_cycles(home, days, awake, seed, bank, dinners):
    hid=home['Synthoria home ID']
    horizon=(len(days)-7)*1440
    used=defaultdict(list)
    requests=[]

    def place(channel, event_id, candidates, partner=None):
        source=int(_rng(seed,event_id,'wave').integers(len(bank[channel])))
        duration=len(bank[channel][source])
        event=dict(channel=channel,event_id=event_id,source_index=source,partner_event_id=partner,
                   reference_wave_seconds=duration,start_s=None,status='unplaceable')
        for minute in candidates:
            start=int(minute)*60
            end=start+duration
            if end>len(awake)*60 or any(start<b and end>a for a,b in used[channel]):
                continue
            used[channel].append((start,end))
            event.update(status='placed',start_s=start)
            break
        requests.append(event)
        return event

    first=days[0]
    all_awake=np.flatnonzero(awake)
    monday=first-timedelta(days=first.weekday())
    population=home['Adults']+home['Children']
    while monday<first+timedelta(days=len(days)-7):
        week=monday.isoformat()
        count=math.ceil(.75*population)
        if home['Children']:
            count=2+int(_rng(seed,hid,week,'third-wash').random()<.2)
        weekdays=sorted(_rng(seed,hid,week,'laundry-days').choice(7,count,replace=False))
        for sequence,weekday in enumerate(weekdays,1):
            d=(monday-first).days+int(weekday)
            if not 0<=d<len(days)-7:continue
            event_id=f'{hid}-{week}-laundry{sequence}'
            offset=d*1440
            candidates=np.flatnonzero(awake[offset:offset+1440])+offset
            target=offset+int(_rng(seed,event_id,'start').integers(540,1200))
            # If the entire home is away on the selected day, try the rest of
            # the same model week, preserving the washer/dryer pair and counts.
            week_start=max(0,(monday-first).days*1440)
            week_end=min(horizon,(monday-first).days*1440+7*1440)
            alternatives=all_awake[np.searchsorted(all_awake,week_start):np.searchsorted(all_awake,week_end)]
            order=candidates[np.argsort(abs(candidates-target),kind='stable')]
            ordered=np.r_[order,alternatives[np.argsort(abs(alternatives-target),kind='stable')]]
            washer=place('washer',event_id+'-washer',ordered,event_id+'-dryer')
            if washer['start_s'] is None:raise ValueError(f'No washer slot: {event_id}')
            earliest=math.ceil((washer['start_s']+washer['reference_wave_seconds'])/60)+5
            place('dryer',event_id+'-dryer',all_awake[np.searchsorted(all_awake,earliest):],washer['event_id'])
        monday+=timedelta(days=7)
    if home['Dishwasher']=='Yes':
        for d,day in enumerate(days[:-7]):
            if day not in dinners:continue
            elapsed=np.flatnonzero(awake[d*1440:(d+1)*1440])
            after=elapsed[elapsed>=dinners[day]]
            pref=dinners[day]+30
            ordered=d*1440+after[np.argsort(abs(after-pref),kind='stable')]
            place('dishwasher',f'{hid}-{day}-dishwasher',ordered)
    return requests
