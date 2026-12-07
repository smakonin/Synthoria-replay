"""Render the F1 service figure from the released network and the Draft 03 geography.

Run python3 Substation/render_f1_service_map.py --pdf from any directory.
SVG generation uses the standard library. PNG and vector PDF export use the
same dependencies and flags as the companion F2 service atlas.
"""
import argparse
import csv
import json
import shutil
from pathlib import Path
from xml.etree import ElementTree as ET

from render_f2_service_atlas import (
    HERE, INK, MUTED, MX, MY, NS, PAPER, View, cartography, circle, coords,
    conductor_label, conductor_title, export_pdf, feature_paths, frame, label, node, path,
    props, rasterize, secondary_label,
)

WIDTH, HEIGHT = 1660, 1140
PRIMARY, PRIVATE, METER, WATER = '#9a3d61', '#65447c', '#126556', '#19667d'
LAND, MILL, BUILDING = '#f1f3e9', '#eeeada', '#d5c8b5'
IDS = {
    'station':'SUB01-F1-OUT', 'yard':'SYN-SUB01', 'site':'SYN-MILL01', 'transformer':'F1-TX-MILL01',
    'meter':'F1-SP-MILL01', 'main':'F1-SW-MILL01', 'plant':'F1-LOAD-PLANT01',
    'control':'F1-CTRL-PUMP01', 'pump':'F1-LOAD-PUMP01', 'intake':'MILL-RIV-IN01',
}
LINE_STYLES = {
    'primary_span': (PRIMARY, 3.3, None),
    'primary_cable': (PRIMARY, 3.3, '7 4'),
    'service_drop': (METER, 3.4, '6 3'),
    'customer_circuit': (PRIVATE, 3.3, '8 3 2 3'),
}


def read_sources():
    town = json.loads((HERE.parent/'Maps/Draft 03/Synthoria Draft 03.geojson').read_text())
    network = json.loads((HERE/'F1 distribution network.geojson').read_text())
    with (HERE/'F1 service connections.csv').open(encoding='utf-8-sig', newline='') as handle:
        (account,) = list(csv.DictReader(handle))
    base = {props(f)['id']: f for f in town['features'] if 'id' in props(f)}
    assets = {props(f)['id']: f for f in network['features']}
    lookup = {**base, **assets}
    if (account['customer_id'] != IDS['site'] or account['service_point_id'] != IDS['meter']
            or account['source_node_id'] != network['source_node']['id'] or account['source_node_id'] != IDS['station']):
        raise ValueError('The F1 figure requires the registered Faux Mill billing service')
    sites = {role: coords(lookup[key]) for role, key in IDS.items() if role not in ('station','yard')}
    sites['station'] = network['source_node']['coordinates']
    if sites['pump'] != coords(base['MILL-PUMP01']):
        raise ValueError('The electrical terminal must coincide with the mapped water pump')
    return base, assets, sites, account


def icon(parent, kind, x, y, size=5.4):
    if kind == 'pole':
        circle(parent,x,y,size,PAPER,PRIMARY,2)
    elif kind in ('intake','station'):
        circle(parent,x,y,size,PAPER,WATER if kind=='intake' else '#704e29',2.6)
        circle(parent,x,y,1.8,WATER if kind=='intake' else '#704e29')
    elif kind == 'transformer':
        path(parent,[(x-size,y),(x,y-size),(x+size,y),(x,y+size)],'#653f25',1.8,fill='#edb463',close=True)
    elif kind in ('pump','plant'):
        path(parent,[(x,y-size),(x+size,y+size),(x-size,y+size)],PRIVATE,1.5,fill=PRIVATE,close=True)
    elif kind in ('main','control'):
        frame(parent,x-size,y-size,2*size,2*size,'#f4ebfb',PRIVATE,1.8)
        path(parent,[(x-size+.6,y+size-.6),(x+size-.6,y-size+.6)],PRIVATE,1.5)
    elif kind == 'meter':
        frame(parent,x-size,y-size,2*size,2*size,PAPER,METER,2.4)
    else:
        raise ValueError(kind)


def leader(group, xy, dx, dy, title, color=INK, anchor=None):
    x,y=xy
    endx,endy=x+dx,y+dy
    if anchor is None:
        anchor='start' if dx>=0 else 'end'
    sign=1 if anchor=='start' else -1
    bend=endx-9*sign
    path(group,[(x,y),(bend,endy),(endx,endy)],color,1.1)
    label(group,endx+5*sign,endy+5,title,16.5,weight='bold',fill=color,anchor=anchor,halo=True)


def working_halls(base):
    # Published rectangles from the freight inset, east/north metres from the
    # mill's southwest corner. They are drawn solely as architectural context.
    ring=coords(base[IDS['site']])[0]
    sw=(min(x for x,y in ring), min(y for x,y in ring))
    for east,north,w,h in ((27,119,94,50),(156,128,61,33)):
        yield [(sw[0]+u/MX,sw[1]+v/MY) for u,v in
               ((east,north),(east+w,north),(east+w,north+h),(east,north+h))]


def geographic_context(plot, view, base):
    # The archived river shoreline is a ring clipped at the old overview's
    # western border. Close it there; the rendered views are well inside.
    for part in feature_paths(base['CEDAR-RIVER']):
        path(plot,[view.point(p) for p in part],'#8ab0b9',1.1,fill='#cce2e7',close=True)
    for key, fill, edge in ((IDS['site'],MILL,'#a89f85'),(IDS['yard'],'#f0dbb3','#a08451')):
        view.trace(plot,base[key],edge,1.25,fill=fill)
    for f in base.values():
        typ=props(f)['layer']
        if typ in ('freight_yard','facility_parking'):
            view.trace(plot,f,'#b8b1a1',.95,fill='#e2ddcd')
        elif typ=='railway':
            view.trace(plot,f,'#9f998b',2.4)
            view.trace(plot,f,'#fcfaf4',1,dash='4 4')
        elif typ in ('freight_access','public_road'):
            view.trace(plot,f,'#bbb8a8',6)
            view.trace(plot,f,'#faf7ed',3.7)
    for ring in working_halls(base):
        path(plot,[view.point(p) for p in ring],'#a99b86',1,fill=BUILDING,close=True)
    view.trace(plot,base['MILL-RIV-CON01'],WATER,2.1,dash='2 4')


def draw_electric_lines(plot,view,assets):
    for ident, f in assets.items():
        if style:=LINE_STYLES.get(props(f)['layer']):
            g=node(plot,'g',data_asset_id=ident)
            node(g,'title').text=ident if props(f)['layer']=='customer_circuit' else conductor_title(props(f))
            color,width,dash=style
            view.trace(g,f,PAPER,width+1.65)
            view.trace(g,f,color,width,dash=dash)


def asset_symbols(plot,view,assets,sites,large):
    for key,f in assets.items():
        if props(f)['layer']=='distribution_pole':
            g=node(plot,'g',data_asset_id=key)
            node(g,'title').text=key
            icon(g,'pole',*view.point(coords(f)),4.3 if not large else 5.3)
    for role in ('intake','station','main','control','plant','pump','transformer','meter'):
        g=node(plot,'g',data_asset_id=IDS[role])
        node(g,'title').text=IDS[role]
        icon(g,role,*view.point(sites[role]),6 if large else (5.5 if role=='station' else 3.9))


def plot_area(root,defs,box,tag,extent,base,assets,sites,large=False):
    frame(root,*box,LAND,'#b9c7b7',1.1)
    clip=node(defs,'clipPath',id=tag)
    frame(clip,*box,'white')
    group=node(root,'g',clip_path=f'url(#{tag})')
    view=View(extent,box)
    geographic_context(group,view,base)
    draw_electric_lines(group,view,assets)
    asset_symbols(group,view,assets,sites,large)
    return group,view


def sample(root,x,y,name,color,dash=None):
    path(root,[(x,y),(x+35,y)],color,3.2,dash=dash)
    label(root,x+44,y+6,name,18,fill=INK)


def pole_number(identifier):
    return str(int(identifier.rsplit('-',1)[-1])).zfill(2)


def render():
    base,assets,sites,account=read_sources()
    poles = {i:f for i,f in assets.items() if props(f)['layer']=='distribution_pole'}
    riser_id = next(props(f)['from_node_id'] for f in assets.values() if props(f)['layer']=='primary_cable')
    riser = coords(poles[riser_id])
    root=ET.Element(f'{{{NS}}}svg',{'width':str(WIDTH),'height':str(HEIGHT),
        'viewBox':f'0 0 {WIDTH} {HEIGHT}','role':'img','aria-labelledby':'title desc',
        'font-family':'Times New Roman, Times, serif'})
    node(root,'title',id='title').text='West Hydro F1 service to Faux Mill and the Cedar River pump'
    node(root,'desc',id='desc').text=(
        'Two north-up maps locate the dedicated West Hydro feeder, its poles, transformer, '
        'meter, and the electrical branch serving the mill river pump. A one-line diagram '
        'identifies the electrical path and the shared mill billing boundary.')
    defs=node(root,'defs')
    frame(root,0,0,WIDTH,HEIGHT,'#f8f8ef')
    frame(root,39,29,5,47,'#44745d')
    label(root,58,53,'West Hydro',34,weight='bold')
    label(root,59,80,'Synthoria Township',19,fill=MUTED)
    label(root,WIDTH-40,69,'F1 service to Faux Mill',43,weight='bold',anchor='end')
    path(root,[(40,96),(WIDTH-40,96)],'#9caf9f',1)
    sample(root,42,122,'Overhead primary',PRIMARY)
    sample(root,268,122,'Buried primary',PRIMARY,'7 4')
    sample(root,483,122,'Transformer to meter',METER,'6 3')
    sample(root,754,122,'Mill electrical circuit',PRIVATE,'8 3 2 3')
    sample(root,1018,122,'River-water connection',WATER,'2 4')
    icon(root,'pole',1339,122,5)
    label(root,1354,128,'Pole',18)
    icon(root,'transformer',1431,122,7)
    label(root,1448,128,'Transformer',18)
    left=(41,202,793,394)
    right=(853,202,766,394)
    for x,box,title in ((40,left,'Substation to mill'),(852,right,'Mill service and pump circuit')):
        frame(root,x,152,box[2]+2,492,PAPER,'#aabaac',1)
        label(root,x+16,184,title,26,weight='bold')

    sw=coords(base[IDS['site']])[0][0]
    extent=[*coords(base[IDS['yard']])[0],sites['intake'],sites['pump'],sites['main'],
            (sw[0],sw[1]+45/MY)]
    left_g,lv=plot_area(root,defs,left,'route-plan',extent,base,assets,sites)
    for i,f in sorted(poles.items()):
        x,y=lv.point(coords(f))
        # Put the first leg's labels west, the cross-town run's above, and
        # the last leg's east of the line to keep distinct stations legible.
        x0,y0=lv.point(sites['station'])
        if x<x0+35:dx,dy,anchor=-10,4,'end'
        elif abs(coords(f)[0]-riser[0])*MX<2:dx,dy,anchor=11,4,'start'
        else:dx,dy,anchor=0,-10,'middle'
        label(left_g,x+dx,y+dy,pole_number(i),14.2,weight='bold',fill=PRIMARY,anchor=anchor,halo=True)
    leader(left_g,lv.point(sites['station']),27,-26,'West Hydro F1 takeoff')
    leader(left_g,lv.point(sites['intake']),-20,-29,'River intake',WATER)
    x,y=lv.point(sites['intake'])
    label(left_g,x+4,y-58,'Cedar River',17,fill=WATER,anchor='end',halo=True)
    x,y=lv.point([sw[0]+14/MX,sw[1]+79/MY])
    label(left_g,x,y,'Faux Mill',21,weight='bold',fill='#725736',halo=True)
    cartography(root,lv,42+792-167,176)
    pole_ids=sorted(poles)
    label(root,56,625,f'Poles {pole_number(pole_ids[0])}–{pole_number(pole_ids[-1])} correspond to {pole_ids[0]} through {pole_ids[-1]}.',17,fill=MUTED)

    # The service-yard view follows the actual terminal chain. Pad the extent for
    # direct map labels, without pulling the upstream trunk into the close view.
    right_extent=[riser,*(sites[k] for k in ('transformer','meter','main','plant','control','pump'))]
    west=min(p[0] for p in right_extent); east=max(p[0] for p in right_extent)
    south=min(p[1] for p in right_extent); north=max(p[1] for p in right_extent)
    right_extent.extend([(west-68/MX, south-28/MY),(east+49/MX, north+27/MY)])
    close,rv=plot_area(root,defs,right,'mill-plan',right_extent,base,assets,sites,True)
    offsets={'transformer':(-32,-21,'Transformer',PRIMARY),'meter':(-30,20,'Electricity meter',METER),
             'main':(28,29,'Main switchboard',PRIVATE),'plant':(16,-15,'Plant loads',PRIVATE),
             'control':(-33,-26,'Pump control',PRIVATE),'pump':(17,22,'Pump',PRIVATE)}
    for role,(dx,dy,title,color) in offsets.items():
        leader(close,rv.point(sites[role]),dx,dy,title,color)
    leader(close,rv.point(riser),-25,-15,'Riser pole '+pole_number(riser_id),PRIMARY)
    cartography(root,rv,1618-167,176)
    label(root,868,625,'Pump terminal F1-LOAD-PUMP01 serves MILL-PUMP01 at the end of the water connection.',16.5,fill=MUTED)

    electrical_diagram(root,account,riser_id,props(assets[IDS['transformer']]))
    conductor_results(root,assets)
    path(root,[(40,HEIGHT-43),(WIDTH-40,HEIGHT-43)],'#9caf9f',1)
    label(root,40,HEIGHT-19,'Synthetic distribution design · one F1 customer',17,fill=MUTED)
    label(root,WIDTH-40,HEIGHT-19,'Public road and river context © OpenStreetMap contributors (ODbL)',17,fill=MUTED,anchor='end')
    return ET.ElementTree(root)


def conductor_results(root,assets):
    meter=props(assets[IDS['meter']])
    frame(root,40,904,1580,177,PAPER,'#aabaac',1)
    label(root,56,935,'Conductors to the mill meter',26,weight='bold')
    label(root,1599,936,
          f"Design import {meter['import_kw']:.1f} kW   ·   Meter drop {meter['import_drop_pct']:.2f}%"
          f"   ·   Line loss {meter['import_allocated_loss_kw']:.2f} kW",19,weight='bold',anchor='end')
    for i,(layer,title) in enumerate((('primary_span','Overhead primary'),('primary_cable','Buried primary'),
                                     ('service_drop','Transformer to billing meter'))):
        x=58+i*520
        sections=[props(f) for f in assets.values() if props(f)['layer']==layer]
        wires=', '.join(sorted({conductor_label(p) for p in sections}))
        length=sum(p['electrical_length_m'] for p in sections)
        loss=sum(p['import_loss_kw'] for p in sections)
        label(root,x,971,title,19,weight='bold')
        label(root,x,996,wires,19)
        label(root,x,1021,f'{length:.1f} m one-way   ·   {loss:.3f} kW line loss',17,fill=MUTED)
    path(root,[(56,1034),(1602,1034)],'#d3dacd',1)
    label(root,57,1064,
          f"Mill meter · {meter['import_meter_ll_min_v']:.1f} V line-to-line"
          f"   ·   {meter['import_meter_ln_min_v']:.1f} V line-to-neutral",18,fill=INK)
    label(root,1599,1064,'Fixed feeder voltage · ideal service transformer · plant and pump included at meter',16.5,fill=MUTED,anchor='end')


def electrical_diagram(root,account,riser_id,transformer):
    g=node(root,'g',id='electrical-one-line')
    node(g,'title').text='Electrical one-line and meter boundary'
    frame(g,40,658,1580,231,PAPER,'#aabaac',1)
    label(g,56,690,'F1 metering and load paths',26,weight='bold')
    label(g,1599,688,'Electrical one-line · schematic',17,fill=MUTED,anchor='end')
    # Carry the primary to the transformer, then show two branches leaving the
    # same switchboard inside the sole billing boundary.
    mid,up,down=774,739,817
    x0,xt,xm,xb,xc,xp=143,391,637,886,1190,1488
    xr=(x0+xt)/2
    for a,b,col,dash in ((x0,xr,PRIMARY,None),(xr,xt,PRIMARY,'7 4'),
                         (xt,xm,METER,'6 3'),(xm,xb,PRIVATE,'8 3 2 3')):
        path(g,[(a,mid),(b,mid)],col,2.8,dash=dash)
    icon(g,'pole',xr,mid,4.5)
    label(g,xr,mid+21,'Riser '+pole_number(riser_id),16,fill=PRIMARY,anchor='middle')
    fork=1021
    for y,end in ((up,xc),(down,xp)):
        path(g,[(xb,mid),(fork,mid),(fork,y),(end,y)],PRIVATE,2.7,dash='8 3 2 3')
    def point(role,x,y,title,id_,orientation=-1):
        icon(g,role,x,y,7)
        label(g,x,y+(orientation*17 if orientation<0 else 26),title,20,weight='bold',anchor='middle',halo=True)
        label(g,x,y+(orientation*40 if orientation<0 else 47),id_,15.5,fill=MUTED,anchor='middle',halo=True)
    point('station',x0,mid,'F1 yard takeoff',account['source_node_id'])
    point('transformer',xt,mid,'Mill transformer',IDS['transformer'])
    label(g,x0,mid+29,f"{transformer['primary_circuit_nominal_kv_ll']:g} kV",17,fill=PRIMARY,anchor='middle')
    label(g,xt,mid+29,f"{transformer['nameplate_kva']:g} kVA",18,weight='bold',anchor='middle')
    point('meter',xm,mid,'Billing meter',account['meter_id'])
    label(g,xm,mid+29,f"{secondary_label(transformer)} · three-phase",17,fill=METER,anchor='middle')
    point('main',xb,mid,'Main switchboard',IDS['main'])
    point('plant',xc,up,'Plant loads',IDS['plant'],1)
    point('control',xc,down,'Pump control',IDS['control'],1)
    point('pump',xp,down,'Cedar River pump','MILL-PUMP01',1)
    label(g,61,822,'All mill electricity, including the pump, passes through one billing meter.',19,fill=INK)
    label(g,61,855,'The withdrawal meter SYN-WM-MILL01 measures river water in m³.',18,fill=WATER)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--svg-only',action='store_true')
    parser.add_argument('--pdf',action='store_true')
    parser.add_argument('--font-dir',type=Path,default=Path('/System/Library/Fonts/Supplemental'))
    parser.add_argument('--soffice',default=shutil.which('soffice') or shutil.which('libreoffice'))
    args=parser.parse_args()
    target=HERE/'F1 mill service map.svg'
    render().write(target,encoding='utf-8',xml_declaration=True)
    if not args.svg_only:
        rasterize(target,target.with_suffix('.png'))
    if args.pdf:
        export_pdf(target,target.with_suffix('.pdf'),args.soffice,args.font_dir)
