"""Canonical joinable views of preserved scenario, configuration and validation registers."""
import csv
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from export_scenario_inputs import RELEASE, LOCAL, clock

STATIC = (
    'F1 mill load connections.csv','F1 service connections.csv','F2 service connections.csv',
    'West Hydro station connections.csv','Synthoria Home Placement.csv','f2-transformer-resize.csv',
    'feeder-customers.csv','service-transformer-ratings.csv','household-lighting-fixtures.csv',
    'household-electricity/channel-inventory.csv','household-electricity/file-inventory.csv')
PERIOD = tuple('household-electricity/'+s+'-validation.csv' for s in ('native-cycle','whole-home','solar-snow'))
DATED = ('ccid-water-rates.csv','western-gas-rates.csv','operating-calendar.csv','station-donor-days.csv',
         'source-block-assignments.csv','pv-initial-snow-cover-2015.csv','lawn-water/sprinkling-events.csv',
         'household-electricity/precipitation-timing.csv')
ORIGINALS = STATIC+PERIOD+DATED
PREFIX = 'normalized-registers/'


def stamp(name,r):
    if name in STATIC:
        return dict(timestamp_utc='',datetime_local='')
    t = datetime(2015,1,1,tzinfo=LOCAL)
    def midnight(field,zone=LOCAL):
        return datetime.fromisoformat(r[field]).replace(tzinfo=zone)
    if name in PERIOD: pass
    elif name=='ccid-water-rates.csv': t=t.replace(year=int(r['year']))
    elif name=='western-gas-rates.csv': t=midnight('effective_from')
    elif name=='operating-calendar.csv': t=midnight('local_date')
    elif name=='station-donor-days.csv': t=midnight('target_local_date',ZoneInfo('America/Vancouver'))
    elif name=='source-block-assignments.csv':
        t=midnight('local_date',ZoneInfo('America/Vancouver'))+timedelta(
            minutes=(900 if r['fictional_channel']=='secondary' else 390)+60*int(r['hour_within_shift']))
    elif name=='pv-initial-snow-cover-2015.csv': t=datetime.fromisoformat(r['initialization_local'])
    elif name=='lawn-water/sprinkling-events.csv':
        t=datetime.fromisoformat(r['date']+'T'+r['start_utc_minus_08']).replace(tzinfo=LOCAL)
    elif name=='household-electricity/precipitation-timing.csv': t=midnight('date').replace(hour=8)
    else: raise ValueError(name)
    return clock(t)


def check_or_write(name,root,verify):
    from itertools import zip_longest
    path=root/PREFIX/name
    with (root/name).open(newline='',encoding='utf-8-sig') as source:
        reader=csv.DictReader(source)
        fields=['timestamp_utc','datetime_local',*reader.fieldnames]
        if verify:
            with path.open(newline='') as copy:
                view=csv.DictReader(copy)
                if view.fieldnames!=fields: raise ValueError('Invalid header: '+name)
                count=0
                for a,b in zip_longest(reader,view):
                    if a is None or b!={**stamp(name,a),**a}: raise ValueError('Changed register row: '+name)
                    count+=1
                return count
        path.parent.mkdir(exist_ok=True,parents=True)
        with path.open('w',newline='') as dest:
            out=csv.DictWriter(dest,fields)
            out.writeheader()
            for row in reader: out.writerow({**stamp(name,row),**row})


if __name__=='__main__':
    for name in ORIGINALS:
        check_or_write(name,RELEASE,False)
        check_or_write(name,RELEASE,True)
