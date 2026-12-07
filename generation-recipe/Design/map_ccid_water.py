"""Terrain-based hydraulic screening for the synthetic CCID map (metres, L/s)."""
import csv
import json
import math
from functools import lru_cache
from pathlib import Path

from PIL import Image
from lxml import etree as ET
from normalize_supporting_csvs import normalize_file

ROOT = Path(__file__).resolve().parents[1]
DRAFT = ROOT/'Maps/Draft 03'
OUT = ROOT/'final_dataset/cedar-creek-watershed'
PLANT = (-117.5448, 49.4445)
TANK = (-117.5465, 49.44525)
JUNCTION = (-117.5435, 49.441)
G = 9.80665
EAST = 111320 * math.cos(math.radians(49.438))
NORTH = 111220


@lru_cache(None)
def tile(x,y):
    return Image.open(ROOT/f'.private/ccid-terrain/{x}-{y}.png').convert('RGB')


def elevation(point):
    lon,lat=point
    world=2**13*256
    x=(lon+180)/360*world-.5
    y=(1-math.asinh(math.tan(math.radians(lat)))/math.pi)*world/2-.5
    height=0
    for a in (math.floor(x),math.floor(x)+1):
        for b in (math.floor(y),math.floor(y)+1):
            r,g,v=tile(a//256,b//256).getpixel((a%256,b%256))
            height+=(256*r+g+v/256-32768)*(1-abs(x-a))*(1-abs(y-b))
    return height


def length(a,b):
    return math.hypot((a[0]-b[0])*EAST,(a[1]-b[1])*NORTH)


def friction(m,diameter,flow):
    return 10.67*m*(flow/1000)**1.852/(130**1.852*diameter**4.8704)


def augment(features):
    by_id={f['properties'].get('id'):f for f in features}
    intake=by_id['CCID-IN01']
    source=intake['geometry']['coordinates']
    intake['properties'].update(service_districts=['Hemlock','Alderbank','Willowbank'],household_accounts=56,
        commercial_account='SYN-GAS01',ground_m=round(elevation(source),2),rated_l_s=.60,downstream_id='CCID-TR01')
    ground=elevation(TANK)
    low,high=ground+1,ground+5
    new=[]
    def add(id,layer,label,kind,coords,**kw):
        new.append(dict(type='Feature',geometry=dict(type=kind,coordinates=coords),
                        properties=dict(id=id,layer=layer,label=label,geometry_basis='Synthetic schematic',**kw)))
    add('CCID-TR01','water_treatment','CCID treatment and transfer pump','Point',PLANT,
        ground_m=round(elevation(PLANT),2),raw_capacity_l_s=.60,recovery=.95,clearwell_water_surface_m=round(elevation(PLANT)+1,2))
    add('CCID-TK01','water_storage','CCID treated-water tank','Point',TANK,ground_m=round(ground,2),
        usable_storage_m3=530,low_water_surface_m=round(low,2),high_water_surface_m=round(high,2))
    for id,a,b,up,down,diam in [('CCID-RAW01',source,PLANT,'CCID-IN01','CCID-TR01',.075),
                                ('CCID-RISE01',PLANT,TANK,'CCID-TR01','CCID-TK01',.075)]:
        add(id,'water_connection',id,'LineString',[a,b],from_id=up,to_id=down,assumed_internal_diameter_m=diam)
    pump_head=high-(elevation(PLANT)+1)+friction(length(PLANT,TANK)*1.30,.075,.57)+2
    duty=math.ceil(pump_head/5)*5
    new[0]['properties'].update(transfer_pump_l_s=.57,transfer_pump_design_head_m=duty)
    rows=[]
    customers=[(f,f['properties']['home_id'],f['geometry']['coordinates']) for f in features if f['properties']['layer']=='home']
    gas=by_id['SYN-GAS01']
    customers.append((gas,'SYN-GAS01',gas['properties']['site_center']))
    for feature,id,point in customers:
        z=elevation(point)
        route=[TANK,JUNCTION,point]
        dist=0
        clearance=float('inf')
        for a,b in zip(route,route[1:]):
            leg=length(a,b)
            count=math.ceil(leg/10)
            for k in range(count+1):
                t=k/count
                pos=[a[j]+t*(b[j]-a[j]) for j in (0,1)]
                line_head=low-friction((dist+t*leg)*1.30,.15,4.91)
                clearance=min(clearance,line_head-(elevation(pos)-1.5))
            dist+=leg
        loss=friction(dist*1.30,.15,4.91)+3
        residual=(low-z-2-loss)*G
        static=(high-z)*G
        prv=static>700
        rows.append([id,*point,z,dist*1.30,loss,residual,static,clearance,prv])
        feature['properties'].update(water_supply_type='Community surface water',water_intake_id='CCID-IN01',
            water_tank_id='CCID-TK01',terrain_ground_m=round(z,2),gravity_residual_kpa=round(residual,1),
            full_tank_static_kpa=round(static,1),water_pressure_reduction_required=prv)
    assert len(rows)==len({r[0] for r in rows})==57
    with (OUT/'gravity-service-screen.csv').open('w',newline='') as f:
        w=csv.writer(f);w.writerow(['customer_id','longitude','latitude','ground_m','assumed_main_length_m','peak_loss_m',
            'low_tank_peak_service_kpa','high_tank_static_ground_kpa','min_main_head_above_pipe_m','pressure_reduction_required'])
        for row in rows:w.writerow([round(v,7) if isinstance(v,float) else v for v in row])
    normalize_file(OUT/'gravity-service-screen.csv',
                   'cedar-creek-watershed/gravity-service-screen.csv')
    print('intake, plant, tank low/high, raw spare head, pump head & duty:',elevation(source),elevation(PLANT),low,high,
          elevation(source)-(elevation(PLANT)+1)-friction(length(source,PLANT)*1.3,.075,.6)-3,pump_head,duty)
    print('lowest residual, highest static, minimum corridor head, PRV count:',
          min((r[6],r[0]) for r in rows),max((r[7],r[0]) for r in rows),min(r[8] for r in rows),sum(r[9] for r in rows),'gas:',rows[-1])
    return new,source


def draw(source):
    path=DRAFT/'Synthoria 2D Draft 03.svg'
    root=ET.parse(str(path)).getroot()
    ns='{http://www.w3.org/2000/svg}'
    for old in root.xpath('//*[@id="ccid-plant-storage"]'):old.getparent().remove(old)
    g=ET.SubElement(root,ns+'g',id='ccid-plant-storage')
    def element(tag,**attr):
        return ET.SubElement(g,ns+tag,{k.replace('_','-'):str(v) for k,v in attr.items()})
    scale=min(994/(.038*EAST),1360/(.0372*NORTH))
    def xy(p):return (541+(p[0]+117.5414)*EAST*scale,830-(p[1]-49.4306)*NORTH*scale)
    a,b,c=map(xy,[source,PLANT,TANK])
    def line(points,**kw):
        element('polyline',points=' '.join(f'{x:.2f},{y:.2f}' for x,y in points),fill='none',**kw)
    line([a,b,c],stroke='#126974',stroke_width=2,stroke_dasharray='4 2')
    element('rect',x=b[0]-4,y=b[1]-4,width=8,height=8,fill='#fff',stroke='#075b61',stroke_width=2)
    element('circle',cx=c[0],cy=c[1],r=5,fill='#176977',stroke='white',stroke_width=1)
    for pt,x,y,label in [(c,c[0]-25,c[1]-15,'530 m³ tank'),(b,b[0]-28,b[1]+24,'Treatment + lift pump')]:
        line([pt,(x+5,y-4)],stroke='#075b61',stroke_width=1.3)
        element('text',x=x,y=y,text_anchor='end',font_size=17,font_weight=700,fill='#075b61',
                paint_order='stroke',stroke='#fffef8',stroke_width=3).text=label
    path.write_bytes(ET.tostring(root,encoding='UTF-8',xml_declaration=True))


if __name__=='__main__':
    for path in [DRAFT/'Synthoria Draft 03.geojson',ROOT/'final_dataset/synthoria-township-map.geojson']:
        data=json.loads(path.read_text())
        features=[f for f in data['features'] if f['properties'].get('id') not in
                  {'CCID-TR01','CCID-TK01','CCID-RISE01','CCID-RAW01'}]
        assets,source=augment(features)
        data['features']=features+assets
        path.write_text(json.dumps(data,ensure_ascii=False,separators=(',',':'))+'\n')
    draw(source)
