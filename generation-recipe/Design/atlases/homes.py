"""Build the household plan atlas. Run with the bundled Python runtime."""
from collections import Counter,defaultdict
import hashlib
import re
import numpy as np
from openpyxl import load_workbook
from drawing import *

def sheet(book,name):
    ws=book[name];ws.reset_dimensions();return list(ws.values)
SOURCE_WORKBOOK=ROOT/'Design/Synthoria Home Inputs.xlsx'
book=load_workbook(SOURCE_WORKBOOK,read_only=True,data_only=True)
home_rows=sheet(book,'Home Inputs')
home_headers=next(r for r in home_rows if 'Synthoria home ID' in r)
home_columns={name:i for i,name in enumerate(home_headers) if name is not None}
homes={r[3]:r for r in home_rows if len(r)>33 and re.fullmatch(r'SYN-H\d\d',str(r[3]))}
workers=Counter(r[1] for r in sheet(book,'Adult Occupations') if len(r)>7 and r[7]=='At home')
book.close()
fixtures=defaultdict(list)
for row in rows(OUT/'household-lighting-fixtures.csv'):fixtures[row['home_id']].append(row)
places={r['home_id']:r for r in rows(OUT/'Synthoria Home Placement.csv')}
cold=json.loads((PILOT/'refrigeration/parameters.json').read_text())
with np.load(PILOT/'inputs/whole_cycle.npz') as z:
    a=z['offsets'];waves=z['watts'];labels=z['labels']
    cycles={name:float(np.median([waves[a[j]:a[j+1]].sum(dtype=float)/3600000 for j in np.where(labels==i)[0]])) for i,name in enumerate(['','Washer','Dryer','Dishwasher']) if i}
def lamps(hid,r):
    key=f"20261204|{hid}|{r['room_or_zone']}|watts".encode()
    rng=np.random.default_rng(int.from_bytes(hashlib.sha256(key).digest()[:8],'little'))
    return [('LED',int(r['outdoor_watts_per_lamp'] or 10))]*int(r['led'])+[('INC',int(v)) for v in rng.integers(60,101,size=int(r['incandescent']))]+[('HAL',int(r['outdoor_watts_per_lamp'] or 0))]*int(r['halogen'])
def lamp(c,x,y,kind):
    color=GREEN if kind=='LED' else GOLD
    c.setLineWidth(.9);c.setStrokeColor(HexColor(color));c.setFillColor(HexColor('#fff9de'))
    c.circle(x,y,3.4,fill=1);line(c,x-2,y-2,x+2,y+2,color,.8);line(c,x-2,y+2,x+2,y-2,color,.8)
def window(c,x,y,X,Y):
    line(c,x,y,X,Y,BLUE,4.5);line(c,x,y,X,Y,'#d3edf0',1.4)
def door(c,x,y,s,side=1):
    line(c,x,y,x,y+.78*s,PAPER,2.8)
    line(c,x,y,x+side*.75*s,y+.10*s,MUTED,.9)
def tags(r):
    t=defaultdict(list)
    for name,items in [('Kitchen 1',['FR','RG']),('Laundry area 1',['WA','DR','HW']),('Living room 1',['TV'])]:t[name]+=items
    if r[32]=='Yes':t['Kitchen 1']+=['DW']
    if workers[r[3]] or r[3]=='SYN-H08':t['Bedroom 1']+=['PC']
    if r[22]=='Electric baseboard':t['Living room 1']+=['BB']
    else:t['Laundry area 1']+=['HT']
    if r[24]=='Portable air conditioner':t['Living room 1']+=['AC']
    if r[24]=='Fixed air conditioner':t['Laundry area 1']+=['AC']
    if 'fireplace' in r[23]:
        t['Living room 1']+=['GF']
        if '2 gas' in r[23]:t['Family room 1']+=['GF'];t['Bedroom 1']+=['EF']
    if 'radiant' in r[23]:t['Bathroom 1']+=['RF','BB']
    if r[23]=='Natural gas boiler':t['Laundry area 1']+=['RB']
    if r[38]:t['Laundry area 1']+=['BAT']
    if 'basement' in r[33].split('Pilot indoor lighting')[0].lower():t['Laundry area 1']+=['BH']
    if 'Chest freezer: 1' in r[33]:
        t['Garage' if 'unheated garage' in r[33] else 'Basement storage 1']+=['FZ']
    return t
def equip(c,x,y,key):
    width=pdfmetrics.stringWidth(key,'B',8)+7
    rect(c,x,y-2,width,11,'#e7edeb','#879f99',.5);text(c,x+width/2,y,key,8,True,align='center');return width
def label(c,x,y,s,maxw,size=12):
    size=min(size,maxw/max(.01,pdfmetrics.stringWidth(s,'B',1)))
    text(c,x,y,s,size,True,align='center')
def banks(names):
    weights={'Living':2,'Family':1.8,'Bedroom':1.25,'Kitchen':1.55,'Dining':1.3,'Bathroom':.8,'Laundry':.85}
    out=[[],[]];sumw=[0.,0.]
    for n in sorted(names,key=lambda n: -weights[n.split()[0]]):
        k=int(sumw[1]<sumw[0]);v=weights[n.split()[0]];out[k].append((n,v));sumw[k]+=v
    return out
def floor(c,r,data,tag,num,x,y,w,d,s,drawn):
    hid=r[3];levels=r[13];ww=w*s;dd=d*s;gap=1.6*s;wing=(ww-gap)/2
    level=lambda n: 2 if levels==2 and (n.startswith('Bedroom') or n.startswith('Bathroom') and n!='Bathroom 1' or n=='Hall 2') else 1
    names=[n for n in data if level(n)==num and n.startswith(('Living','Family','Bedroom','Kitchen','Dining','Bathroom','Laundry'))]
    # Keep all sleeping spaces reachable from the upper landing; utility bays open directly to the hall.
    rooms=banks(names);front=[]
    rect(c,x,y,ww,dd,'#f7f4e9',INK,2)
    hall=f'Hall {num}';drawn.add(hall)
    for side,bank in enumerate(rooms):
        X=x if side==0 else x+wing+gap;Y=y
        stair=2.6*s if levels==2 and side==1 else 0
        for j,(name,wt) in enumerate(bank):
            rh=(dd-stair)*wt/sum(v for _,v in bank)
            rect(c,X,Y,wing,rh,'#fffdf6' if name.startswith(('Bedroom','Living','Family')) else '#edf3ef',INK,1.3)
            wall=X+wing if side==0 else X
            door(c,wall,Y+rh*.10,s,-1 if side==0 else 1)
            win=min(1.4*s,rh*.45);outer=X if side==0 else X+wing
            window(c,outer,Y+rh*.5-win/2,outer,Y+rh*.5+win/2)
            if j==0:
                width=min(wing*.50,1.9*s);mid=X+wing*.50;window(c,mid-width/2,y,mid+width/2,y);front.append(((mid-x)/s,width/s))
            mid=X+wing/2
            label(c,mid,Y+rh*.54,name.replace(' room 1',' room').replace(' area 1','').removesuffix(' 1') if not name.startswith(('Bedroom','Bathroom')) else name,wing-8)
            light=data[name]
            for k,(kind,_) in enumerate(light):lamp(c,mid+11*(k-(len(light)-1)/2),Y+rh*.82,kind)
            if tag[name]:
                dx=sum(pdfmetrics.stringWidth(v,'B',8)+10 for v in tag[name])
                tx=mid-dx/2
                for v in tag[name]:tx+=equip(c,tx,Y+rh*.15,v)+3
            drawn.add(name);Y+=rh
        if stair:
            rect(c,X,y+dd-stair,wing,stair,'#efe9db')
            for j in range(1,10):
                xx=X+wing*j/10;line(c,xx,y+dd-stair,xx,y+dd-stair+stair*.45,MUTED,.7)
            door(c,X,y+dd-stair+.20*s,s,1)
            label(c,X+wing/2,y+dd-stair*.35,'Stair  ↑' if num==1 else 'Stair  ↓',wing-12)
            if num==1:
                drawn.add('Stairway 1')
                for kind,_ in data['Stairway 1']:lamp(c,X+wing*.88,y+dd-stair*.25,kind)
    cx=x+ww/2
    c.saveState();c.translate(cx-3,y+dd*.50);c.rotate(90);text(c,0,0,hall,11,True,align='center');c.restoreState()
    for j,(kind,_) in enumerate(data[hall]):lamp(c,cx+6,y+dd*(.28+j*.36),kind)
    if num==1:
        line(c,cx-.45*s,y,cx+.45*s,y,PAPER,3);line(c,cx-.45*s,y,cx-.40*s,y+.9*s,MUTED,1)
        if 'Rear entrance' in data:line(c,cx-.45*s,y+dd,cx+.45*s,y+dd,PAPER,3)
        for name,side in [('Front entrance','front'),('Unit entrance','front'),('Rear entrance','rear'),('Side path','side')]:
            if name in data:
                xx,yy=(cx+s*.64,y-6) if side=='front' else (cx+s*.64,y+dd+6) if side=='rear' else (x+ww+7,y+dd*.48)
                lamp(c,xx,yy,data[name][0][0]);drawn.add(name)
        if r[42]:
            ex=x+ww+12;ey=y+16
            rect(c,ex,ey,30,16,PALE,GREEN);text(c,ex+15,ey+4,'EVSE',9,True,align='center')
    return front
def schedule(r,groups):
    hid=r[3];ua=r[12]*{'Basic':1.8,'Standard':1.2,'Upgraded':.8}[r[16]];cap=48*ua
    result=[]
    def add(name,desc):result.append((name,desc))
    add('Lighting', 'Indoor lamps grouped by input wattage when lit.')
    for tech,title in [('LED','Indoor LED'),('INC','Indoor incandescent')]:
        counts=groups['indoor',tech]
        if counts:add(title,', '.join(f'{n} × {w} W' for w,n in sorted(counts.items())))
    for tech in ('LED','HAL'):
        counts=groups['outdoor',tech]
        if counts:add('Exterior '+('LED' if tech=='LED' else 'halogen'),', '.join(f'{n} × {w} W' for w,n in counts.items())+' while lit.')
    add('FR  Refrigerator',f"1 × cycling compressor; reference mean {cold['fridge']['training']['daily_kwh_equivalent']:.2f} kWh/day.")
    if 'Chest freezer: 1' in r[33]:add('FZ  Chest freezer',f"1 × cycling compressor; reference mean {cold['freezer']['training']['daily_kwh_equivalent']:.2f} kWh/day.")
    add('RG  Range','1 × '+('2.0 kW electric' if r[28]=='Electricity' else '3.0 kW gas input')+' during modelled cooking.')
    if r[32]=='Yes':add('DW  Dishwasher',f"1 × variable cycle after dinner; bank median {cycles['Dishwasher']:.2f} kWh/cycle.")
    freq='2 washes/week; 20% of weeks have 3' if r[19] else f'{math.ceil(.75*r[18])} wash cycles/week'
    add('WA / DR  Laundry',f"1 washer + 1 vented dryer; {freq}. One dry per wash. Bank medians {cycles['Washer']:.2f} / {cycles['Dryer']:.2f} kWh/cycle.")
    tank_L=float(r[home_columns['Confirmed hot water tank capacity (L)']])
    burner_BTU_h=float(r[home_columns['Confirmed water heater burner input (BTU/h)']])
    assert tank_L>0 and burner_BTU_h>0,(hid,'Missing water-heater capacity or input rating')
    add('HW  Hot water',f'1 gas storage tank, {tank_L:g} L; {burner_BTU_h:,.0f} BTU/h burner input. Fuel follows hot-water demand; no assigned electric controls.')
    add('TV  Electronics','8 W household standby + 80 W evening TV when awake.')
    if workers[hid] or hid=='SYN-H08':
        add('PC  Workstation',f'{workers[hid]} × 140 W for at-home work shifts.' if workers[hid] else '140 W during assigned home work periods.')
        if hid=='SYN-H08':add('PC  Extra work period','140 W on the additional late work schedule.')
    add('Other plug loads','Variable residual based on donor demand and occupancy; individual devices unspecified.')
    dual=hid in ('SYN-H01','SYN-H03','SYN-H29','SYN-H31')
    gas=r[22] if 'gas' in r[22] else r[23] if dual else ''
    if gas:
        add('HT  '+gas.replace('Natural gas','Gas'),f'{cap*3.41214:,.0f} BTU/h delivered; '+('300 W blower.' if 'furnace' in gas else '50 W circulation pump.'))
    if 'Heat pump' in (r[22],r[23]):
        change=2 if hid in ('SYN-H01','SYN-H29') else -2
        hcap=ua*(24-change) if dual else cap
        add('HT  Heat pump',f'{hcap/1000:.2f} kW heat / outdoor COP (1.4–4.0) = electric kW.'+(f' Gas at or below {change} °C.' if dual else ''))
    if r[22]=='Geothermal':add('HT  Ground-source heat pump',f'{cap/1000:.2f} kW heat / 3.5 COP while heating.')
    if r[22]=='Electric baseboard':add('BB  Baseboards',f'{cap/1000:.2f} kW electric total while on; symbol shows representative emitter.')
    if r[23]=='Natural gas boiler' and not dual:add('RB  Radiant boiler',f'{cap*.25*3.41214:,.0f} BTU/h supplemental heat + 50 W pump.')
    if 'radiant' in r[23]:add('RF / BB  Supplemental','1 × 1.5 kW radiant zone + 1 × 1.5 kW baseboard; cycle together.')
    if 'fireplace' in r[23]:
        multi='2 gas' in r[23];add('GF  Gas fireplace',f'{2 if multi else 1} × 15,000 BTU/h delivered; 0 W electric.')
        if multi:add('EF  Bedroom fireplace','1 × 1.5 kW electric while awake in room in heating mode.')
    if r[24]!='No air conditioning':
        add('AC  '+r[24],('1.0 kW input; 2.0 kW cooling.' if 'Portable' in r[24] else f'{ua*12/1000:.2f} kW cooling / outdoor COP (3.0–4.5) = electric kW.'))
    if r[42]:add('EVSE  Home charging',f"{'BEV' if r[39] else 'PHEV'}; {r[42]:g} kW wall limit, {r[45]:g} kWh usable; energy depends on trips.")
    if r[35]:add('PV  Rooftop generation',f'{r[35]:g} kW DC / {r[53]:g} kW AC inverter; {r[36]:g}° azimuth, {r[37]:g}° tilt.')
    if r[38]:add('BAT  Battery',f'{r[38]:g} kWh usable; {r[38]*.5:g} kW bidirectional limit, 90% efficiency each way.')
    return result
def elevation(c,x,y,w,height,levels,roof,front,s):
    width=w*s;ht=height*s;wall=min(ht-.25*s,(levels*2.8+.32)*s) if roof!='Flat' else ht-.25*s
    rect(c,x,y,width,wall,'#f2ecdf',INK,1.5)
    for j in range(1,int(wall/6)):line(c,x,y+j*6,x+width,y+j*6,'#ddd5c6',.45)
    if roof=='Shed':points=[(x-4,y+wall),(x-4,y+wall+4),(x+width+4,y+ht),(x+width+4,y+wall)]
    elif roof=='Flat':points=[(x-4,y+wall),(x-4,y+ht),(x+width+4,y+ht),(x+width+4,y+wall)]
    elif roof=='Hip':points=[(x-4,y+wall),(x+width*.24,y+ht),(x+width*.76,y+ht),(x+width+4,y+wall)]
    else:points=[(x-4,y+wall),(x+width*.5,y+ht),(x+width+4,y+wall)]
    poly(c,points,'#cad2ce')
    if roof=='Cross-gable':poly(c,[(x+width*.05,y+wall),(x+width*.29,y+ht*.91),(x+width*.53,y+wall)],'#e3e5da')
    for i,windows in enumerate(front):
        for off,span in windows:
            xx=x+(off-span/2)*s;yy=y+(i*2.8+1.0)*s
            rect(c,xx,yy,span*s,1.1*s,'#d7edef',BLUE);line(c,xx+span*s/2,yy,xx+span*s/2,yy+1.1*s,BLUE,.8)
    rect(c,x+width/2-.45*s,y,.9*s,2.05*s,'#c5b79d')
    line(c,x-12,y,x+width+12,y,MUTED)
def run():
    path=OUT/'synthoria-home-floor-plans.pdf';c=pdf(path,'Synthoria • Household floor plans and equipment')
    assert set(homes)==set(fixtures)==set(places) and len(homes)==56
    for idx,(hid,r) in enumerate(sorted(homes.items()),1):
        place=places[hid];fx=fixtures[hid];data={q['room_or_zone']:lamps(hid,q) for q in fx};tag=tags(r)
        group=defaultdict(Counter)
        for q in fx:
            for tech,wt in data[q['room_or_zone']]:group[q['location'],tech][wt]+=1
        levels=r[13];basement='Basement storage 1' in data;garage='Garage exterior' in data
        bsarea=12 if basement else 0;main=(r[12]-bsarea)/levels
        # Use the township building aspect, oriented to its parcel's street approach.
        outline=ASSET[r[6]]['geometry']['coordinates'][0];dx=(max(p[0] for p in outline)-min(p[0] for p in outline))*72400;dy=(max(p[1] for p in outline)-min(p[1] for p in outline))*111200
        drive=next(f['geometry']['coordinates'] for f in MAP if f['properties'].get('layer')=='driveway_approach' and f['properties'].get('parcel_id')==r[5])
        az=math.degrees(math.atan2((drive[0][0]-drive[-1][0])*72400,(drive[0][1]-drive[-1][1])*111200))%360
        ratio=dx/dy if round(az/90)%2==0 else dy/dx
        w=math.sqrt(main*ratio);d=main/w
        denominator=next(n for n in (75,100,125,150,175,200) if w*2834.646/n<=420 and d*2834.646/n<=352)
        s=2834.646/denominator
        head(c,hid+'   /   '+r[4],f"{place['dwelling_form'].capitalize()}   ·   {r[12]} m² conditioned   ·   {levels} above-grade storey"+('s' if levels==2 else '')+f"   ·   {r[18]} adult(s), {r[19]} child(ren)   ·   Meter {r[7]}",f'HOUSEHOLD ATLAS    {idx:02d} / 56')
        section(c,42,H-132,'Storey plans');text(c,42,H-156,f'1:{denominator} at A2 actual size   •   Front at foot of plan, facing approximately {az:.0f}° true   •   Overall {w:.2f} × {d:.2f} m',14)
        drawn=set();front=[]
        for num in range(1,levels+1):
            cx=278+(num-1)*495
            xx=cx-w*s/2;yy=H-560+(352-d*s)/2
            front.append(floor(c,r,data,tag,num,xx,yy,w,d,s,drawn))
            text(c,cx,H-589,('Ground floor' if num==1 else 'Upper floor')+f'   ·   {main:g} m²',15,True,align='center')
        xbase=42
        if levels==1:
            section(c,555,H-228,'Reading the plan')
            para(c,555,H-253,'Blue openings mark assumed windows. Door leaves open from the hall. Each crossed circle is one lamp. Green symbols are LEDs; amber symbols are incandescent indoors or halogen outdoors.',393,15,21)
            para(c,555,H-355,'Equipment codes match the schedule at right. Appliances sharing a room are grouped within it. Exterior lamps sit just outside their respective walls.',393,15,21)
        bar(c,47,H-611,s);text(c,250,H-616,'Window',12);window(c,222,H-612,244,H-612);lamp(c,345,H-612,'LED');text(c,355,H-616,'LED',12);lamp(c,421,H-612,'INC');text(c,432,H-616,'Incandescent / halogen',12)
        line(c,42,H-642,1015,H-642,'#a4b7ae');section(c,42,H-677,'Front elevation')
        es=min(25,340/w,210/r[14]);elevation(c,65,277,w,r[14],levels,r[15],front,es)
        text(c,52,249,f'{r[15]} roof   ·   {r[14]:g} m overall height',13);bar(c,52,228,es)
        section(c,452,H-677,'Roof and accessory spaces')
        left=460;low=306
        # Roof plan uses the same front bearing and proportions as the floor plans.
        ss=min(135/w,116/d);rw=w*ss;rd=d*ss
        rect(c,left,low,rw,rd,'#ebece2');line(c,left+rw*.5,low,left+rw*.5,low+rd,'#85958b')
        if r[35]:
            rect(c,left+rw*.12,low+rd*.23,rw*.72,rd*.55,'#bdd6dd',BLUE)
            text(c,left+rw*.48,low+rd*.48,'PV',11,True,BLUE,'center')
            angle=math.radians(r[36]-az);cx=left+rw*.5;cy=low+rd*.45
            ex=cx-20*math.sin(angle);ey=cy-20*math.cos(angle);line(c,cx,cy,ex,ey,BLUE,1.6)
            text(c,left,low-20,f'Array faces {r[36]:g}° true',11)
        else:text(c,left+rw/2,low+rd*.5,'No PV',11,align='center')
        text(c,left,low-37,'Roof plan • front below',11)
        tx=640
        if basement or garage:
            ww,dd=(4,3) if basement else (3.4,6);ss=17
            rect(c,tx,low,ww*ss,dd*ss,'#f0ede4');equip(c,tx+7,low+12,'FZ')
            if basement:
                drawn.add('Basement storage 1');lamp(c,tx+ww*ss*.65,low+dd*ss*.75,data['Basement storage 1'][0][0])
            else:
                drawn.add('Garage exterior');lamp(c,tx+ww*ss*.65,low-6,data['Garage exterior'][0][0])
            text(c,tx,low-24,'Partial basement' if basement else 'Detached garage',12,True)
            text(c,tx,low-43,f'{ww:g} × {dd:g} m   •   1:{2834.646/ss:.0f}',11)
            para(c,tx,low-63,'BH marks the basement stair hatch in the laundry area.' if basement else 'Unheated; assumed near driveway.',164,11)
            if basement:
                # The WA/DR utility bay is the basement access point.
                assert 'FZ' in tag['Basement storage 1']
        elif r[42]:para(c,tx,low+45,'EVSE at front-side parking apron. Charger position is assumed.',185,13)
        if r[42] and (basement or garage):text(c,452,212,'EVSE shown at front-side parking apron.',12)
        if levels==2:assert len(front[0])==2 and len(front[1])==2
        assert drawn==set(data),(hid,drawn^set(data))
        assert abs(w*d*levels+bsarea-r[12])<1e-6
        section(c,42,169,'Geometry and model assumptions')
        msg=f"Workbook area is divided equally across recorded storeys after reserving {bsarea} m² for conditioned basement storage. The mapped building aspect is rescaled to that area. Dimensions use the wall centreline; the 1.6 m hall joins all rooms. Window, door, equipment and roof-array positions are illustrative. "
        msg+=('Apartment-derived homes show the modelled unit and its frontage only. ' if 'apartment' in place['dwelling_form'] else '')
        msg+='The lighting model uses a shared indoor daylight factor; these drawn windows do not change its existing loads.'
        para(c,42,145,msg,966,13.5,18)
        line(c,1032,72,1032,H-115,'#a4b7ae')
        section(c,1053,H-132,'Installed equipment and modelled demand')
        yy=H-162
        for k,v in schedule(r,group):
            text(c,1053,yy,k,14,True);yy=para(c,1053,yy-17,v,W-1096,13.3,16)-8
        assert yy>63,(hid,yy)
        line(c,42,60,W-42,60,GREEN)
        text(c,42,38,'Synthoria Township   /   Modelled residential architecture',12,True)
        text(c,W-42,38,'Sources: Home Inputs workbook · placement register · household fixture inventory · production household pilot, seed 20261204',11,align='right')
        c.bookmarkPage(hid);c.addOutlineEntry(hid,hid);c.showPage()
    c.save()
if __name__=='__main__':run()
