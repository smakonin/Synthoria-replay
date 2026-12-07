"""Generate each township home's domestic-water requests on the production clock.

Generalizes the audited H05 event model while preserving its streams and timing.
Run using Python with numpy, pandas, and openpyxl. The bundled primary runtime
can supply openpyxl when the existing production plotting environment lacks it.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
CODE = ROOT / 'Article/pilot/2026-12-04-households'
DEFAULT_OUT = ROOT / 'Article/.build/township-utilities-water'
SEED = 20261204
N_DAYS = 1096
N = N_DAYS * 1440
LOCAL = timezone(timedelta(hours=-8))
ORIGIN = datetime(2015, 1, 1, tzinfo=LOCAL)

try:
    import openpyxl
except ModuleNotFoundError:
    fallback = Path('/Users/stephen/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/lib/python3.12/site-packages')
    if fallback.exists():
        sys.path.append(str(fallback))
    import openpyxl

sys.path.insert(0, str(CODE))
from appliance_schedule import _rng
from generate_household_loads import inputs
from production_activity import resident_days
from routines import _sleep_window


def sha(path):
    with Path(path).open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def stamp(minutes):
    return ORIGIN + timedelta(minutes=float(minutes))


def strings(value):
    # Preserve fractional event ends; minute arrays retain interval-start times.
    dt = stamp(value)
    return dt.astimezone(timezone.utc).isoformat().replace('+00:00','Z'), dt.isoformat(sep=' ')


def feasible_starts(mask, length):
    size = int(math.ceil(length - 1e-12))
    if size > len(mask):
        return np.array([], dtype=np.int64)
    sums = np.r_[0, np.cumsum(mask, dtype=np.int64)]
    return np.flatnonzero(sums[size:] - sums[:-size] == size)


def generate_home(home_id, output, record=None, occupancy=None, seed=SEED,
                  source_hashes=None, write_trials=True):
    """Write one full-calendar request package; no township-wide minute CSV here.

    occupancy may be a one-home slice of the orchestrator's cached public count
    matrix. record may be the frozen inputs()[home_id] dictionary. Supplied source
    hashes are carried into provenance to avoid rehashing shared large files.
    """
    HID = str(home_id)
    if not HID.startswith('SYN-H') or not 1 <= int(HID[-2:]) <= 56:
        raise ValueError('Expected a SYN-H01 through SYN-H56 home identifier')
    OUT = Path(output)
    RAW = ROOT / f'.private/native-household-run/H{int(HID[-2:]):02d}/{HID}'
    SEED = int(seed)
    OUT.mkdir(parents=True, exist_ok=True)
    supplied_hashes = source_hashes or {}
    workbook_path = ROOT/'final_dataset/Synthoria Home Inputs.xlsx'
    workbook_hash = supplied_hashes.get(str(workbook_path.relative_to(ROOT))) or sha(workbook_path)
    if record is None:
        record = inputs()[HID]
        assert sha(workbook_path) == workbook_hash, 'Workbook changed while loading'
    assert record['values']['Synthoria home ID'] == HID
    (OUT/'water-inputs.json').write_text(json.dumps(record,default=str,indent=2)+'\n')
    h = record['values']
    shower_flow = float(h['Confirmed fixed showerhead flow (L/min)'])
    flush_L = float(h['Confirmed toilet flush volume (L/flush)'])
    bathroom_L = float(h['Confirmed warm bathroom tap flow (L/min)']) * float(h['Confirmed warm bathroom handwash duration (s)']) / 60
    kitchen_L = float(h['Confirmed warm kitchen tap flow (L/min)']) * float(h['Warm kitchen tap running time per meal preparation event (s)']) / 60
    bathroom_L = int(bathroom_L) if bathroom_L.is_integer() else bathroom_L
    kitchen_L = int(kitchen_L) if kitchen_L.is_integer() else kitchen_L
    dishwasher = h['Dishwasher'] == 'Yes'
    school_values = record['school_record']['values'] if record.get('school_record') else {}
    assert shower_flow > 0 and flush_L in (6.,13.2)
    assert bathroom_L == 2 and kitchen_L == 3
    assert h['Confirmed showerhead delivery target (°C)'] == 40
    assert h['Confirmed bathtub fill target (°C)'] == 40
    assert h['Confirmed warm tap delivery target (°C)'] == 40
    days = [ORIGIN.date() + timedelta(days=i) for i in range(N_DAYS)]
    people, present, awake_home, work, trips = resident_days(record, days, SEED)

    # Production's awake array is home-only. Toilet trials need awake time at
    # all locations, so reproduce exactly the production sleep windows first.
    sleeping = np.zeros_like(present)
    bedtime = np.zeros((len(people), N_DAYS), dtype=float)
    waketime = np.zeros_like(bedtime)
    for j, person in enumerate(people):
        for d in range(-1, N_DAYS):
            day = ORIGIN.date() + timedelta(days=d)
            lo, hi = _sleep_window(record, person, day, SEED)
            a = int((lo.to_pydatetime() - ORIGIN).total_seconds()/60)
            b = int((hi.to_pydatetime() - ORIGIN).total_seconds()/60)
            sleeping[j,max(a,0):min(b,N)] = True
            if d >= 0:
                bedtime[j,d] = a - d*1440
            if 0 <= d+1 < N_DAYS:
                waketime[j,d+1] = b - (d+1)*1440
    for j, person in enumerate(people):
        if person['group'] == 'preschool':
            sleeping[j].reshape(N_DAYS,1440)[:,780:840] = True
    awake_all = ~sleeping
    assert np.array_equal(awake_home, present & awake_all)
    special_awake_override = False
    for j,person in enumerate(people):
        if person['id']=='SYN-H08-A01':
            weekdays=np.repeat([day.weekday() for day in days],1440)
            minutes=np.tile(np.arange(1440),N_DAYS)
            special=((np.isin(weekdays,[1,3])&(minutes>=1290))
                     |(np.isin(weekdays,[2,4])&(minutes<30))
                     |((weekdays==5)&(minutes>=1290)&(minutes<1410)))
            override=special&present[j]
            awake_home[j]|=override
            awake_all[j]|=override
            for d in range(N_DAYS):
                a=int(d*1440+bedtime[j,d])
                while a < N and awake_all[j,a]:
                    a+=1
                if a < N:
                    bedtime[j,d]=a-d*1440
            special_awake_override=True
    assert np.array_equal(awake_home,present&awake_all)

    # Confirm all generated presence minutes against the public occupancy file.
    if occupancy is None:
        public = pd.read_csv(ROOT/'final_dataset/household-occupancy-minute.csv', usecols=['timestamp_utc', HID])
        assert len(public) == N
        expected_clock = pd.date_range('2015-01-01T08:00:00Z', periods=N, freq='min')
        assert pd.DatetimeIndex(pd.to_datetime(public.timestamp_utc, utc=True)).equals(expected_clock)
        occupancy = public[HID].to_numpy()
        del public
    occupancy = np.asarray(occupancy)
    assert occupancy.shape == (N,)
    assert np.array_equal(present.sum(axis=0), occupancy), f'{HID}: occupancy differs from production'

    arrays = {key: np.zeros(N, dtype=np.float64) for key in [
        'cold_L','warm40_L','washer30_L','direct_tank_L',
        'shower_L','toilet_L','bathroom_tap_L','kitchen_tap_L','washer_L','dishwasher_L',
        'bath_L','manual_dishwashing_L']}
    ledger = []
    daily_trials = []
    personally_busy = np.zeros_like(present)
    shower_busy = np.zeros(N, dtype=bool)
    kitchen_busy = np.zeros(N,dtype=bool)

    def add(event_id, fixture, start, duration, volume, category, *, person='', supervisor='',
            activity_id='', source='', source_index='', target='', location='home',
            volume_profile=None, water_running_duration=None, supervised_duration='',
            performer_fallback=False, deferred_to_later_day=False, delay_minutes=0):
        start = float(start)
        duration = float(duration)
        # volumes are per minute of the running event, unless a discrete fill
        # is specified. First/last shower minutes retain fractional volume.
        if volume_profile is None:
            first = int(math.floor(start))
            last = int(math.ceil(start + duration))
            rate = volume/duration if duration else 0.0
            volume_profile = [(i, max(0.0,min(i+1,start+duration)-max(i,start))*rate)
                              for i in range(first,last)]
        in_period = 0.0
        for i, litres in volume_profile:
            if 0 <= i < N:
                arrays[category][i] += litres
                arrays[fixture + '_L'][i] += litres
                in_period += litres
        ts, local = strings(start)
        end_ts, end_local = strings(start + duration)
        ledger.append({
            'timestamp_utc':ts,'datetime_local':local,
            'event_id':event_id,'home_id':HID,'person_id':person,'supervisor_id':supervisor,
            'performer_fallback':performer_fallback,
            'deferred_to_later_day':deferred_to_later_day,
            'delay_after_requested_start_minutes':delay_minutes,
            'fixture':fixture,'water_category':category,
            'start_minute_from_origin':format(start,'.10f'),
            'end_exclusive_minute_from_origin':format(start+duration,'.10f'),
            'end_exclusive_utc':end_ts,'end_exclusive_local':end_local,
            'running_duration_minutes':duration if water_running_duration is None else water_running_duration,
            'activity_duration_minutes':duration,'supervised_duration_minutes':supervised_duration,
            'requested_volume_L':volume,
            'volume_in_release_L':in_period,'target_temperature_C':target,
            'location':location,'activity_id':activity_id,
            'activity_source':source,'source_index':source_index,
            'boundary_censored':in_period < volume-1e-8,
        })

    # Toilet trials follow the confirmed equal-awake-minute-block rule. Away
    # visits remain in the ledger with zero household water, not imputed use.
    toilet_trials = []
    at_home_visits = 0
    for d, day in enumerate(days):
        offset = d*1440
        for j, person in enumerate(people):
            rng = _rng(SEED,HID,person['id'],day,'toilet-v1')
            count = int(rng.choice([4,5,6],p=[.25,.5,.25]))
            all_awake = np.flatnonzero(awake_all[j,offset:offset+1440])
            blocks = np.array_split(all_awake,count)
            chosen = [offset+int(rng.choice(block)) for block in blocks]
            home_count = 0
            for k, t in enumerate(chosen):
                event_id = f"{person['id']}-{day}-toilet-{k+1:02}"
                home = bool(present[j,t])
                home_count += int(home)
                personally_busy[j,t] = True
                volume = flush_L if home else 0.0
                add(event_id,'toilet',t,1,volume,'cold_L',person=person['id'],
                    source='resident routine and toilet trial',location='home' if home else 'away')
                if home:
                    at_home_visits += 1
                    # The refill can proceed while hands are washed. Both
                    # quantities are assigned to the same confirmed minute.
                    add(event_id+'-handwash','bathroom_tap',t+.5,.5,bathroom_L,'warm40_L',
                        person=person['id'],activity_id=event_id,source='toilet visit',target=40)
            ts, local = strings(offset)
            toilet_trials.append({'timestamp_utc':ts,'datetime_local':local,'date_local':str(day),'person_id':person['id'],
                                  'all_location_visits':count,'at_home_visits':home_count})

    meals = json.loads((RAW/'meals.json').read_text())
    meal_count = 0
    for k, meal in enumerate(meals):
        t = int(meal['start'])
        if not 0 <= t < N:
            continue
        meal_count += 1
        activity = f"{HID}-meal-{meal['kind']}-{t}"
        cook = int(meal['cook'])
        assert awake_home[cook,t:int(meal['end'])].all()
        personally_busy[cook,t:min(N,int(meal['end']))] = True
        for diner in meal['residents']:
            personally_busy[diner,int(meal['end']):min(N,int(meal['end'])+5)] = True
        add(activity+'-kitchen-tap','kitchen_tap',t,.5,kitchen_L,'warm40_L',
            person=people[cook]['id'],activity_id=activity,source='meals.json',source_index=k,target=40)
        kitchen_busy[t]=True

    # Preschoolers receive baths, never an additional school-age shower trial.
    # One adult supervises the entire drawn duration. Bath and shower share a
    # conservative single resource, while only the first four bath minutes fill.
    bath_trials = []
    bath_count = 0
    bath_unresolved = []
    adult_indices = [j for j,p in enumerate(people) if p['group']=='adult']
    preschool_indices = [j for j,p in enumerate(people) if p['group']=='preschool']
    for d, day in enumerate(days):
        off = d*1440
        for j in preschool_indices:
            person = people[j]
            rng = _rng(SEED,HID,person['id'],day,'bath-v1')
            duration = float(rng.triangular(15,20,25))
            pure_choices = {a:feasible_starts(awake_home[j,off:off+1440] & awake_home[a,off:off+1440],duration)
                            for a in adult_indices}
            eligible = any(len(v) for v in pure_choices.values())
            chance = float(school_values['Confirmed daily bath chance per eligible preschooler'])
            selected = bool(rng.random() < chance) if eligible else False
            ts, local = strings(off)
            trial = {'timestamp_utc':ts,'datetime_local':local,'date_local':str(day),
                     'person_id':person['id'],'eligible':eligible,'chance':chance,'selected':selected,
                     'sampled_duration_minutes':duration,'placed':False,'supervisor_id':'',
                     'start_minute_from_origin':'','fallback_from_preferred':False}
            if selected:
                target = bedtime[j,d]-duration-5
                best = None
                for a in adult_indices:
                    allowed = (awake_home[j,off:off+1440] & awake_home[a,off:off+1440]
                               & ~personally_busy[j,off:off+1440] & ~personally_busy[a,off:off+1440]
                               & ~shower_busy[off:off+1440])
                    choices = feasible_starts(allowed,duration)
                    if len(choices):
                        start = int(choices[np.argmin(abs(choices-target))])
                        candidate = (abs(start-target),start,a)
                        if best is None or candidate < best:
                            best = candidate
                if best is None:
                    bath_unresolved.append({'person_id':person['id'],'date_local':str(day),
                                            'duration':duration,'reason':'Busy supervision/resource despite home-awake eligibility'})
                else:
                    _,start,a = best
                    t = off+start
                    size = int(math.ceil(duration))
                    assert awake_home[[j,a],t:t+size].all()
                    assert not personally_busy[[j,a],t:t+size].any()
                    assert not shower_busy[t:t+size].any()
                    personally_busy[[j,a],t:t+size] = True
                    shower_busy[t:t+size] = True
                    bath_count += 1
                    fill_L = float(school_values['Confirmed mixed bath fill (L)'])
                    flow = float(school_values['Confirmed tub fill rate (L/min)'])
                    assert fill_L==40 and flow==10
                    add(f'{person["id"]}-{day}-bath','bath',t,duration,fill_L,'warm40_L',
                        person=person['id'],supervisor=people[a]['id'],source='resident routine and supervised bath trial',
                        target=40,volume_profile=[(t+i,10.) for i in range(4)],
                        water_running_duration=4,supervised_duration=duration)
                    trial.update(placed=True,supervisor_id=people[a]['id'],start_minute_from_origin=t,
                                 fallback_from_preferred=abs(start-target)>1)
            bath_trials.append(trial)
    assert not bath_unresolved, (HID,bath_unresolved[:3])

    # A shower trial is based only on the confirmed home+awake eligibility.
    # Placement then respects the single conservative shower resource, toilet
    # minutes and known meal duties without resampling the trial or duration.
    unresolved = []
    shower_count = 0
    for d, day in enumerate(days):
        offset = d*1440
        # Hashed ordering avoids assigning the same resident permanent priority.
        order = sorted(range(len(people)),key=lambda j:hashlib.sha256(
            f"shower-order-v1|{day}|{people[j]['id']}".encode()).digest())
        for j in order:
            person = people[j]
            if person['group'] == 'preschool':
                continue
            rng = _rng(SEED,HID,person['id'],day,'shower-v1')
            duration = float(rng.triangular(float(h['Confirmed minimum shower duration (min)']),
                                            float(h['Confirmed most likely shower duration (min)']),
                                            float(h['Confirmed maximum shower duration (min)'])))
            eligible = len(feasible_starts(awake_home[j,offset:offset+1440],duration)) > 0
            chance = float(h['Confirmed adult shower chance per eligible day']) if person['group']=='adult' else float(school_values['Confirmed daily shower chance per eligible school-age child'])
            selected = bool(rng.random() < chance) if eligible else False
            preference = person['row']['Usual shower time (pilot assignment)'] if person['group']=='adult' else 'Before bed'
            ts, local = strings(offset)
            trial = {'timestamp_utc':ts,'datetime_local':local,'date_local':str(day),'person_id':person['id'],'group':person['group'],
                     'eligible':eligible,'chance':chance,'selected':selected,
                     'sampled_duration_minutes':duration,'usual_preference':preference,
                     'placed':False,'start_minute_from_origin':'','fallback_from_preferred':False}
            if selected:
                allowed = awake_home[j,offset:offset+1440] & ~personally_busy[j,offset:offset+1440] & ~shower_busy[offset:offset+1440]
                choices = feasible_starts(allowed,duration)
                target = waketime[j,d]+5 if preference=='After waking' else bedtime[j,d]-duration-5
                if not len(choices):
                    unresolved.append({'person_id':person['id'],'date_local':str(day),'duration':duration})
                else:
                    start = int(choices[np.argmin(abs(choices-target))])
                    t = offset + start
                    nminutes = int(math.ceil(duration))
                    assert awake_home[j,t:t+nminutes].all()
                    assert not personally_busy[j,t:t+nminutes].any()
                    assert not shower_busy[t:t+nminutes].any()
                    shower_busy[t:t+nminutes] = True
                    personally_busy[j,t:t+nminutes] = True
                    volume = shower_flow*duration
                    event_id = f"{person['id']}-{day}-shower"
                    add(event_id,'shower',t,duration,volume,'warm40_L',person=person['id'],
                        source='resident routine and shower trial',target=40)
                    shower_count += 1
                    trial.update(placed=True,start_minute_from_origin=t,
                                 fallback_from_preferred=abs(start-target)>1)
            daily_trials.append(trial)

    assert not unresolved, unresolved[:3]

    # The native meal end is sit-down start. Its known five-minute common
    # sit-down is kept before manual washing; no longer meal is inferred.
    manual_dish_count = 0
    manual_carryover = []
    manual_unresolved = []
    manual_adult_fallbacks = 0
    manual_next_day_deferrals = []
    if not dishwasher:
        assert h['Shared manual dishwashing draws per at-home dinner'] == 1
        assert h['Shared after-dinner dishwashing tap duration (min)'] == 2
        for k, meal in enumerate(meals):
            if meal['kind'] != 'dinner' or not 0 <= int(meal['start']) < N:
                continue
            manual_dish_count += 1
            desired = int(meal['end']) + 5
            day_end = min(N, (int(meal['start'])//1440 + 1)*1440)
            best = None
            fallback = False
            candidates=[list(meal['residents']),[j for j,p in enumerate(people)
                                                   if p['group']=='adult' and j not in meal['residents']]]
            for tier,group in enumerate(candidates):
                for j in group:
                    if desired < day_end:
                        available = (awake_home[j,desired:day_end] & ~personally_busy[j,desired:day_end]
                                     & ~kitchen_busy[desired:day_end])
                        choices = feasible_starts(available,2)
                        if len(choices):
                            candidate = (desired+int(choices[0]), j)
                            if best is None or candidate < best:
                                best = candidate
                if best is not None:
                    fallback=tier==1
                    break
            if best is None and desired < N:
                # Some late solo diners sleep immediately after the known
                # sit-down while the other adults are already asleep. Retain
                # the chore and its12L, moving to the next available morning
                # interval within24h, using existing next-day routine evidence.
                next_start=max(desired,day_end)
                next_end=min(N,desired+1440)
                for tier,group in enumerate(candidates):
                    for j in group:
                        if next_start < next_end:
                            available=(awake_home[j,next_start:next_end]
                                       & ~personally_busy[j,next_start:next_end]
                                       & ~kitchen_busy[next_start:next_end])
                            choices=feasible_starts(available,2)
                            if len(choices):
                                candidate=(next_start+int(choices[0]),j)
                                if best is None or candidate < best:
                                    best=candidate
                    if best is not None:
                        fallback=tier==1
                        break
            if best is None:
                if desired >= N:
                    # Preserve the request beyond the calendar; do not invent
                    # 2018 awake/location evidence or move the draw into 2017.
                    t, j = desired, int(meal['cook'])
                    manual_carryover.append({'activity_id':f'{HID}-meal-dinner-{meal["start"]}',
                                             'litres':12.,'timestamp_utc':strings(t)[0]})
                else:
                    manual_unresolved.append({'meal_index':k,'start':meal['start'],
                                              'desired':desired,'reason':'No two-minute same-day participant or adult interval with free kitchen tap'})
                    continue
            else:
                t,j = best
                personally_busy[j,t:t+2] = True
                kitchen_busy[t:t+2] = True
                manual_adult_fallbacks+=int(fallback)
            deferred=t//1440 > int(meal['start'])//1440
            if deferred:
                manual_next_day_deferrals.append({'activity_id':f'{HID}-meal-dinner-{meal["start"]}',
                                                 'litres':12.,'timestamp_utc':strings(t)[0],
                                                 'person_id':people[j]['id'],'delay_minutes':t-desired})
            activity = f'{HID}-meal-dinner-{meal["start"]}'
            add(activity+'-manual-dishwashing','manual_dishwashing',t,2,12,'warm40_L',
                person=people[j]['id'],activity_id=activity,source='meals.json',source_index=k,
                target=40,volume_profile=[(t,6.),(t+1,6.)],performer_fallback=fallback,
                deferred_to_later_day=deferred,delay_minutes=t-desired)
    assert not manual_unresolved, (HID, manual_unresolved[:3])

    appliances = json.loads((RAW/'appliances.json').read_text())
    washer_cycles = dishwasher_cycles = 0
    appliance_carryover = []
    for k, event in enumerate(appliances):
        if event['status'] != 'placed' or event['channel']=='dryer':
            continue
        start = event['start_s']/60
        duration = event['reference_wave_seconds']/60
        if not 0 <= start < N:
            continue
        eid = event['event_id']
        if event['channel']=='washer':
            washer_cycles += 1
            wash_minutes = min(3,int(math.ceil(duration/2)))
            rinse_start = int(math.floor(duration/2))
            rinse_minutes = min(3,int(math.ceil(duration-rinse_start)))
            for stage,lo,sz,cat,target in [('wash',0,wash_minutes,'washer30_L',30),
                                          ('rinse',rinse_start,rinse_minutes,'cold_L','')]:
                profile = [(int(start)+lo+i,30/sz) for i in range(sz)]
                add(eid+'-'+stage,'washer',start+lo,sz,30,cat,
                    activity_id=eid,source='appliances.json',source_index=k,target=target,
                    volume_profile=profile)
        elif event['channel']=='dishwasher':
            dishwasher_cycles += 1
            for fill,lo in enumerate([0,int(math.floor(duration/3)),int(math.floor(2*duration/3))]):
                add(eid+f'-fill-{fill+1}','dishwasher',start+lo,1,5,'direct_tank_L',
                    activity_id=eid,source='appliances.json',source_index=k,
                    target='current tank temperature',volume_profile=[(int(start)+lo,5)])
                if start+lo >= N:
                    appliance_carryover.append({'activity_id':eid,'fill':fill+1,'litres':5,
                                               'timestamp_utc':strings(start+lo)[0]})

    arrays['domestic_L'] = arrays['cold_L']+arrays['warm40_L']+arrays['washer30_L']+arrays['direct_tank_L']
    assert np.all(np.isfinite(arrays['domestic_L']))
    assert all(np.all(v>=0) for v in arrays.values())
    fixture_sum = sum(arrays[k] for k in ['shower_L','toilet_L','bathroom_tap_L','kitchen_tap_L','washer_L','dishwasher_L','bath_L','manual_dishwashing_L'])
    assert np.allclose(arrays['domestic_L'],fixture_sum,atol=1e-10)
    assert np.isclose(arrays['toilet_L'].sum(),flush_L*at_home_visits)
    assert np.isclose(arrays['bathroom_tap_L'].sum(),bathroom_L*at_home_visits)
    assert np.isclose(arrays['kitchen_tap_L'].sum(),kitchen_L*meal_count)
    assert np.isclose(arrays['manual_dishwashing_L'].sum()+sum(x['litres'] for x in manual_carryover),12*manual_dish_count)
    assert np.max(arrays['kitchen_tap_L']+arrays['manual_dishwashing_L'])<=6+1e-10
    assert np.isclose(arrays['bath_L'].sum(),40*bath_count)
    assert np.isclose(arrays['washer_L'].sum(),60*washer_cycles)
    carryover_L = sum(x['litres'] for x in appliance_carryover)
    assert np.isclose(arrays['dishwasher_L'].sum()+carryover_L,15*dishwasher_cycles)
    assert np.isclose(sum(e['volume_in_release_L'] for e in ledger),arrays['domestic_L'].sum())

    temporary_npz = OUT/'water-request-minute.tmp.npz'
    np.savez_compressed(temporary_npz,**arrays,
                        start_utc=np.array('2015-01-01T08:00:00Z'),interval_seconds=np.array(60),
                        home_id=np.array(HID))
    temporary_npz.replace(OUT/'water-request-minute.npz')
    ledger.sort(key=lambda row:(float(row['start_minute_from_origin']),row['event_id']))
    assert len({r['event_id'] for r in ledger}) == len(ledger)
    with (OUT/'water-events.csv').open('w',newline='') as handle:
        writer = csv.DictWriter(handle,fieldnames=list(ledger[0]))
        writer.writeheader();writer.writerows(ledger)
    if write_trials:
        if daily_trials:
            with (OUT/'shower-trials.csv').open('w',newline='') as handle:
                writer=csv.DictWriter(handle,fieldnames=list(daily_trials[0]));writer.writeheader();writer.writerows(daily_trials)
        with (OUT/'toilet-trials.csv').open('w',newline='') as handle:
            writer=csv.DictWriter(handle,fieldnames=list(toilet_trials[0]));writer.writeheader();writer.writerows(toilet_trials)
        if bath_trials:
            with (OUT/'bath-trials.csv').open('w',newline='') as handle:
                writer=csv.DictWriter(handle,fieldnames=list(bath_trials[0]));writer.writeheader();writer.writerows(bath_trials)

    daily = pd.DataFrame({k:v.reshape(N_DAYS,1440).sum(axis=1) for k,v in arrays.items()})
    timestamps=pd.date_range('2015-01-01',periods=N_DAYS,freq='D',tz=LOCAL)
    daily.insert(0,'timestamp_utc',timestamps.tz_convert('UTC').strftime('%Y-%m-%dT%H:%M:%SZ'))
    daily.insert(1,'datetime_local',timestamps.strftime('%Y-%m-%d %H:%M:%S-08:00'))
    daily.insert(2,'home_id',HID)
    daily.to_csv(OUT/'water-daily.csv',index=False,float_format='%.9f')
    example=daily.loc[timestamps.date==date(2017,5,24)].iloc[0].to_dict()
    sources = [ROOT/'final_dataset/Synthoria Home Inputs.xlsx',ROOT/'final_dataset/household-occupancy-minute.csv',
               RAW/'appliances.json',RAW/'meals.json',ROOT/'Design/freshwater-system.md',
               CODE/'production_activity.py',CODE/'routines.py',CODE/'generate_household_loads.py',
               CODE/'production_travel.py',CODE/'appliance_schedule.py']
    summary = {
        'home_id':HID,'status':'full-calendar township household water generation',
        'start_utc':'2015-01-01T08:00:00Z','end_exclusive_utc':'2018-01-01T08:00:00Z',
        'timezone':'fixed UTC-08:00 year round','interval_seconds':60,'minutes':N,'seed':SEED,
        'source_sha256':{str(p.relative_to(ROOT)):(supplied_hashes.get(str(p.relative_to(ROOT))) or (workbook_hash if p.name=='Synthoria Home Inputs.xlsx' else sha(p))) for p in sources},
        'renderer_sha256':sha(Path(__file__)),
        'array_units':'litres in the named one-minute interval; numeric equivalent L/min',
        'requested_domestic_L':float(arrays['domestic_L'].sum()),
        'fixture_totals_L':{k:float(arrays[k].sum()) for k in ['shower_L','toilet_L','bathroom_tap_L','kitchen_tap_L','washer_L','dishwasher_L',
        'bath_L','manual_dishwashing_L']},
        'showers':shower_count,'baths':bath_count,'manual_dishwashing_events':manual_dish_count,
        'manual_dishwashing_adult_non_diner_fallbacks':manual_adult_fallbacks,
        'manual_dishwashing_next_day_deferrals':manual_next_day_deferrals,
        'shower_flow_L_per_minute':shower_flow,'toilet_flush_L':flush_L,
        'production_special_awake_override':special_awake_override,
        'at_home_toilet_visits':at_home_visits,
        'all_location_toilet_visits':sum(x['all_location_visits'] for x in toilet_trials),
        'meal_preparation_draws':meal_count,'washer_cycles':washer_cycles,'dishwasher_cycles':dishwasher_cycles,
        'maximum_requested_domestic_L_in_one_minute':float(arrays['domestic_L'].max()),
        'right_censored_appliance_fills':appliance_carryover,
        'right_censored_manual_dishwashing':manual_carryover,
        'example_day':example,'unresolved_events':unresolved,
        'assumptions':[
            f'Confirmed home shower flow {shower_flow:g} L/min; triangular4/8/12-minute durations, adult0.70 and schoolchild0.85 trials per eligible person-day.',
            'Trial RNG keyed independently by seed, home, resident, date and model-version label. Shower candidate duration drawn before eligibility/trial.',
            'Conservative shared bath/shower resource. Schedule long supervised baths first, then showers and finally short manual dishwashing chores; reserve personal and fixture time without resampling trials or durations.',
            'After-waking preferred start is5min after actual wake; before-bed preferred finish is5min before actual bedtime. Choose nearest feasible start in same localday; retain original trial and duration.',
            'Shower scheduling order is date/resident-hash sorted to avoid permanent priority. A shower blocks its last fractional minute conservatively.',
            'Confirmed toilet all-location visits use4/5/6 probabilities0.25/0.50/0.25 and one uniform awake minute per equal-sized block. Away visits use zero household water.',
            f'At-home toilet refill uses {flush_L:g} L cold in its minute, with {bathroom_L:g} L warm handwashing in its final30seconds; mechanical refill and handwashing may overlap.',
            'Each actual meal-preparation event triggers one shared3L mixed40C tap draw in its first minute.',
            'Washer uses30L mixed30C wash at cycle start and30L cold rinse at floor(D/2); each fill is spread over3available stage minutes.',
            'Dishwasher uses3x5L direct tank fills at offsets0,floor(D/3),floor(2D/3). Last calendar-crossing fill is kept in ledger as right-censored carryover; no extra2017draw is invented.',
            'Preschool baths use one50%trial per eligible child-day, triangular15/20/25-minute full supervision, and40L mixed fill in the first4minutes at10L/min. Bath and shower share one conservative resource.',
            'Non-dishwasher homes draw12L for each shared dinner group after the existing5-minute common sit-down; use the earliest2-minute awake/home personally free dinner-participant interval, or an available household adult if no participant fits. If no same-day slot exists, defer within24h using next-day routine evidence, preserving12L/activityID and recording delay. Reserve the single kitchen tap against meal tap draws and other manual dishwashing. Performer fallback and cross-day delay are flagged. Native meal end is preparation end/sit-down start, not observed meal completion.',
            'Zero leaks, cold-only discretionary taps, irrigation or inferred unlisted activities are added. Irrigation remains separate and must be joined once by parcel.',
            'Child resident IDs are stable integration labels from the production helper, not workbook-approved individual roster IDs.',
            'SYN-H08-A01 reproduces production explicit_loads home-only late-night awake overrides. Before-bed preference uses the next actual sleep onset after the override; same-local-day eligibility remains required.'
        ],
        'checks':{'1440_per_day_and_consecutive_UTC':True,'all_released_occupancy_minutes_match':True,
                  'home_awake_shower_eligibility':True,'single_shower_no_overlap':True,
                  'no_shower_toilet_or_meal_overlap':True,'no_unplaced_selected_showers':True,
                  'full_bath_child_and_adult_home_awake':True,'no_unplaced_selected_baths':True,
                  'shared_bath_shower_no_overlap':True,'manual_dishwashing_volume_and_participant':True,
                  'nonnegative_finite_volumes':True,'fixture_and_target_categories_balance':True,
                  'flush_and_handwash_counts':True,'per_cycle_washer_water':True,
                  'per_cycle_dishwasher_water_with_carryover':True,'event_and_minute_totals_match':True}
    }
    (OUT/'water-generation.json').write_text(json.dumps(summary,indent=2)+'\n')
    return summary


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('home_id')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    output = args.output or DEFAULT_OUT/args.home_id
    summary = generate_home(args.home_id, output)
    print(json.dumps(summary,indent=2))
