"""Register facility atlas geometry on the existing Draft 03 GeoJSON and SVG maps."""
import json
import math
from pathlib import Path
import sys
from lxml import etree as ET
import site_geometry as site

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'Substation'))
from update_f2_maps import NS, panel_projection, EXTENTS, svg

DRAFT=ROOT/'Maps/Draft 03'
GEO=DRAFT/'Synthoria Draft 03.geojson'
SVG=DRAFT/'Synthoria 2D Draft 03.svg'
OWNER='facility-atlas'
EXTENTS.update({'freight-yard':(-117.5431,49.41696,-117.5320,49.42002),
                'freight-corridor':(-117.5375,49.4159,-117.5210,49.42195)})
COLORS={'building':'#74a994','proposed service road':'#ad642a','forecourt':'#e7e4d8',
        'canopy':'#c9e4e6','pump island':'#a77945','convenience store':'#d4b48a',
        'walkway':'#d1ddc5','delivery apron':'#d9cfaa','parking bay':'#faf8e9',
        'EV pavement':'#e9e7da','EV stall':'#ebf3e5','dual-port pedestal':'#147568',
        'transfer area':'#eacb86'}
def points(f):
    g=f['geometry'];return g['coordinates'][0] if g['type']=='Polygon' else g['coordinates']
def geometry(assets):
    origin=points(assets['SYN-MILL01'])[0]
    def metric(p):return (p[0]-origin[0])*72400,(p[1]-origin[1])*111200
    def inverse(x,y):return [round(origin[0]+x/72400,10),round(origin[1]+y/111200,10)]
    data=[]
    def emit(id,kind,label,parent,pts,closed=True,**props):
        data.append(dict(type='Feature',properties=dict(id=id,layer='facility_layout',layout_kind=kind,
                    label=label,facility_id=parent,geometry_basis='Synthetic facility atlas',source=OWNER,**props),
                    geometry=dict(type='Polygon' if closed else 'LineString',coordinates=[pts+[pts[0]]] if closed else pts)))
    def box(id,kind,label,site_id,b,convert,**props):
        x,y,w,h=b
        pts=[convert(*v) for v in [(x,y),(x+w,y),(x+w,y+h),(x,y+h)]]
        emit(id,kind,label,site_id,pts,width_m=w,depth_m=h,**props)
    for x,y,w,h,n,label in site.MILL_BUILDINGS:
        box('MILL-BLD-'+n,'building',label,'SYN-MILL01',(x,y,w,h),inverse,building_number=n)
    road=site.service_road(metric(points(assets['ST-SERVICE'])[-1]),metric(points(assets['SYN-SUB01'])[0])[1])
    emit('MILL-RD-SUB01','proposed service road','Proposed mill–substation service road','SYN-MILL01',
         [inverse(*p) for p in road],False,width_m=6,length_m=round(sum(math.dist(a,b) for a,b in zip(road,road[1:])),2),
         from_asset='ST-SERVICE',to_asset='SYN-SUB01',status='proposed')
    for prefix in ('GAS','EV'):
        parent='SYN-'+prefix+'01'
        a,b,_,d=map(metric,points(assets[parent])[:4]);w=math.dist(a,b);h=math.dist(a,d)
        def local(x,y):
            return inverse(a[0]+x*(b[0]-a[0])/w+y*(d[0]-a[0])/h,a[1]+x*(b[1]-a[1])/w+y*(d[1]-a[1])/h)
        items=([('FORECOURT','forecourt','Gas forecourt',(4,5,w-10,h-10)),
                ('CANOPY','canopy','Fuel canopy',site.CANOPY),
                ('STORE','convenience store','Grasshoppers convenience store',site.STORE),
                ('WALK','walkway','Customer walk',site.CUSTOMER_WALK),
                ('DELIVERY','delivery apron','Delivery apron',site.DELIVERY)]+
               [(f'PUMP-{i}','pump island',f'Pump island {i}',v) for i,v in enumerate(site.ISLANDS,1)]+
               [(f'BAY-{i}','parking bay',f'Store parking {i}',v) for i,v in enumerate(site.STORE_BAYS,1)]
               if prefix=='GAS' else
               [('PAVEMENT','EV pavement','EV lot circulation area',site.EV_PAVEMENT),
                ('WALK','walkway','Charging walkway',site.EV_WALK),('TRANSFER','transfer area','Striped transfer area',site.TRANSFER)]+
               [(f'STALL-{i}','EV stall',f'EV stall {i}',v) for i,v in enumerate(site.EV_BAYS,1)]+
               [(f'PED-{k}','dual-port pedestal','Dual-port charger '+k,v) for k,v in zip('AB',site.PEDESTALS)])
        for suffix,kind,label,bounds in items:box(prefix+'-'+suffix,kind,label,parent,bounds,local)
    return data
def path(g,f,project,stroke,fill='none',width=1):
    pts=points(f);xy=[project(p) for p in pts];closed=f['geometry']['type']=='Polygon'
    d='M'+' '.join(f'{x:.3f},{y:.3f}' for x,y in xy)+('Z' if closed else '')
    el=svg(g,'path',d=d,fill=fill,stroke=stroke,stroke_width=width,stroke_linejoin='round',data_asset_id=f['properties']['id'])
    svg(el,'title').text=f['properties'].get('label',f['properties']['id'])
    return el
def overlay(g,data,project,scale,detail=False):
    for f in data:
        p=f['properties'];k=p['layout_kind']
        if k=='proposed service road':
            path(g,f,project,'#fff5df',width=max(2,6*scale+1.4))
            path(g,f,project,COLORS[k],width=max(1.15,6*scale))
            continue
        e=path(g,f,project,'#405a54',COLORS[k],.8 if detail else .36)
        if detail and k=='transfer area':e.set('fill','url(#facility-atlas-stripes)')
        if detail and k in ('building','EV stall'):
            corners=points(f);x,y=project([(corners[0][j]+corners[2][j])/2 for j in (0,1)])
            label(g,x,y+4,p.get('building_number',p['label'].split()[-1]),11,'middle')
def label(g,x,y,s,size,anchor='start',color='#263f38',bold=False):
    svg(g,'text',x=round(x,2),y=round(y,2),fill=color,font_size=size,text_anchor=anchor,font_weight=700 if bold else 400).text=s

def draw_weather_station(root, station):
    """Place the same station point in the overview and the Alderbank inset."""
    for old in root.xpath('//*[@data-role="weather-station"]'):
        old.getparent().remove(old)
    if station is None:
        return

    props = station['properties']
    lon, lat = station['geometry']['coordinates']
    ink, paper = '#69335d', '#fffdf5'
    for panel in ('overview', 'detailSN'):
        group = root.find(f'.//{NS}g[@clip-path="url(#{panel})"]')
        project, (left, top, width, height) = panel_projection(root, panel)
        x, y = project((lon, lat))
        symbol = svg(group, 'g', data_role='weather-station', data_asset_id=props['id'])
        svg(symbol, 'title').text = props['label']
        if panel == 'overview':
            # Lead the name west of the highway, clear of the residential lots.
            tx, ty = x - 88, y + 13
            leader = f'M{x:.2f},{y:.2f} l-22,8 H{tx+4:.2f}'
            svg(symbol, 'path', d=leader, fill='none', stroke=paper, stroke_width=4)
            svg(symbol, 'path', d=leader, fill='none', stroke=ink, stroke_width=1.3)
            name, anchor = props['label'], 'end'
        else:
            tx, ty = x, y - 13
            name, anchor = 'Weather station', 'middle'
            note_x, note_y = left + .62 * width, top + .48 * height
            label(symbol, note_x, note_y, f'Station at {lat:.4f}° N, {-lon:.4f}° W', 16, color=ink)
        svg(symbol, 'text', x=f'{tx:.2f}', y=f'{ty:.2f}', text_anchor=anchor,
            fill=ink, stroke=paper, stroke_width=3, stroke_linejoin='round',
            paint_order='stroke', font_size=16, font_weight=700).text = name
        svg(symbol, 'circle', cx=f'{x:.3f}', cy=f'{y:.3f}', r=7, fill=paper,
            stroke=ink, stroke_width=2)
        svg(symbol, 'circle', cx=f'{x:.3f}', cy=f'{y:.3f}', r=3, fill=ink)

def subpanel(g,assets,data,mill):
    xmin,xmax=(65,748) if mill else (1000,1512)
    y0,y1=112,597
    ids=['SYN-MILL01','SYN-SUB01'] if mill else ['SYN-GAS01','SYN-EV01']
    active=[f for f in data if (f['properties']['facility_id']=='SYN-MILL01')==mill]
    corners=[p for i in ids for p in points(assets[i])]
    west=min(p[0] for p in corners);east=max(p[0] for p in corners)
    south=min(p[1] for p in corners);north=max(p[1] for p in corners)
    s=min((xmax-xmin-64)/((east-west)*72400),(y1-y0-76)/((north-south)*111200))
    def project(p):return (xmin+xmax)/2+(p[0]-(west+east)/2)*72400*s,(y0+y1)/2-(p[1]-(south+north)/2)*111200*s
    clip=svg(g,'clipPath',id='atlas-'+('mill' if mill else 'retail'))
    svg(clip,'rect',x=xmin,y=y0,width=xmax-xmin,height=y1-y0)
    box=svg(g,'g',clip_path='url(#'+clip.get('id')+')')
    svg(box,'rect',x=xmin,y=y0,width=xmax-xmin,height=y1-y0,fill='#edf0e6',stroke='#aebfb3')
    for i in ids:path(box,assets[i],project,'#718577','#e0e6d6',1.4)
    for i in (['MILL-PARK01','MILL-YD-WOOD01','MILL-YD-LOG01','MILL-YD-TRUCK01'] if mill else []):
        path(box,assets[i],project,'#969980','#d8d4ba')
    for i in (['ST-SERVICE','MILL-RD-LOG01','MILL-RAIL-SP01'] if mill else ['RD-RIVERSIDE','GAS-RD-IN01','EV-RD-IN01']):
        path(box,assets[i],project,'#848b7e',width=(2 if 'RAIL' in i else max(2,5*s)))
    overlay(box,active,project,s,True)
    if not mill:
        for feature in active:
            props=feature['properties'];kind=props['layout_kind']
            if kind not in ('convenience store','dual-port pedestal'):continue
            pts=points(feature);x,y=project([(pts[0][j]+pts[2][j])/2 for j in (0,1)])
            if kind=='convenience store':
                label(box,x,y+4,'Store',13,'middle')
            else:
                svg(box,'path',d=f'M{x:.2f},{y-2:.2f}v-9',stroke='#147568',stroke_width=1)
                label(box,x,y-14,props['label'][-1],12,'middle')
    if mill:
        x,y=project(points(assets['SYN-SUB01'])[0]);label(box,x-8,y-12,'West Hydro',16)
    else:
        for i in ('GAS-RD-IN01','EV-RD-IN01'):
            x,y=project(points(assets[i])[-1]);label(box,x-36,y-12,'Entry',13,'end')
    n=100 if mill else 10;x=xmin+17;y=y1-12
    svg(box,'path',d=f'M{x},{y-4}v4h{n*s}v-4',stroke='#31473c',fill='none',stroke_width=1.7)
    label(box,x,y-8,f'{n} m',13)
    x=767 if mill else 1530;y=145
    if mill:
        for *_,n,name in site.MILL_BUILDINGS:
            label(g,x,y,n+'   '+name,17);y+=29
        y+=24;label(g,x,y,'Service road',18,bold=True);y+=26
        label(g,x,y,'Ochre · proposed',16);label(g,x,y+23,'6 m wide',16)
    else:
        for title,lines in [('Public EV lot',['Four numbered stalls','Two dual-port pedestals','Transfer area beside stall 4']),('Grasshoppers',['Two islands beneath canopy','Store, customer walk and','delivery apron to the east','Five customer parking bays'])]:
            label(g,x,y,title,20,bold=True);y+=30
            for txt in lines:label(g,x,y,txt,17);y+=25
            y+=25
def render(pathname,data,assets):
    tree=ET.parse(str(pathname));root=tree.getroot()
    for old in root.xpath('//*[@data-role="facility-atlas"]'):old.getparent().remove(old)
    for name in ('overview','detailWEST','freight-yard','freight-corridor'):
        group=root.find('.//'+NS+'g[@clip-path="url(#'+name+')"]')
        project,_=panel_projection(root,name)
        if name=='freight-yard':
            for old in list(group):
                if old.get('fill')=='#c7ad8b' or old.text=='Processing buildings':group.remove(old)
        over=svg(group,'g',data_role=OWNER)
        if name in ('overview','detailWEST'):
            anchor=group.find(NS+'g[@data-role="f2-distribution"]')
            anchor.addprevious(over)
        else:
            anchor=next(child for child in group if child.tag==NS+'text')
            anchor.addprevious(over)
        x,y=project([0,0]);xx,_=project([1/72400,0]);overlay(over,data,project,xx-x)
    g=svg(root,'g',data_role=OWNER,id='facility-atlas-details',transform='translate(0 2719)',data_bottom=3340)
    pat=svg(svg(g,'defs'),'pattern',id='facility-atlas-stripes',width=5,height=5,patternUnits='userSpaceOnUse')
    svg(pat,'rect',width=5,height=5,fill='#eddba9');svg(pat,'path',d='M-1,1L1,-1M0,5L5,0M4,6L6,4',stroke='#b19453',stroke_width=1)
    svg(g,'rect',x=44,y=4,width=1870,height=608,rx=8,fill='#f7f7ed',stroke='#bccab9')
    label(g,65,46,'West Bank facilities',32,bold=True)
    label(g,1890,43,'Facility atlas geometry   ·   North up',18,'end')
    label(g,65,90,'Faux Mill and the proposed road to West Hydro',22,bold=True)
    label(g,1000,90,'Riverside Highway frontage',22,bold=True)
    for mill in (True,False):subpanel(g,assets,data,mill)
    root.set('height','3340');root.set('viewBox','0 0 1960 3340');root.find(NS+'rect').set('height','3340')
    desc=root.find(NS+'desc');note=' Facility atlas insets show the eight mill buildings, proposed service road to West Hydro, fuel forecourt, convenience store and four-stall EV lot.'
    if note not in desc.text:desc.text+=note
    draw_weather_station(root, assets.get('SYN-WX01'))
    return ET.tostring(tree,encoding='UTF-8',xml_declaration=True)
def main():
    geo=json.loads(GEO.read_text());base=[f for f in geo['features'] if f['properties'].get('source')!=OWNER]
    assets={f['properties']['id']:f for f in base if 'id' in f['properties']}
    data=geometry(assets);ids=[f['properties']['id'] for f in data]
    assert len(set(ids))==len(data) and not set(ids)&set(assets)
    updated=render(SVG,data,assets);geo['features']=base+data
    GEO.write_text(json.dumps(geo,ensure_ascii=False,separators=(',',':'))+'\n');SVG.write_bytes(updated)
if __name__=='__main__':main()
