"""Render the synthetic West Hydro station plan and its electrical single-line.

Run python3 Substation/render_station_yard.py --pdf to export SVG, PNG and vector
PDF. Use --svg-only to omit the PNG. Both export helpers are shared with the
feeder atlases. The standalone group station-single-line can also be embedded in
the West Hydro service map at the view box recorded on that group.
"""

import argparse
import csv
import json
import shutil
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

from render_f2_service_atlas import (
    HERE, INK, MUTED, MX, MY, NS, PAPER, View, cartography, circle, coords,
    export_pdf, frame, label, node, path, props, rasterize,
)

WIDTH, HEIGHT = 1480, 1000
BORDER = '#a9bbad'
SUPPLY = '#644868'
BUS = '#30675b'
WEST = '#9a3d61'
COMMUNITY = '#285777'
TRANSFORMER = '#8d561d'
FILLS = {
    'incoming_gantry': '#ede4ef', 'incoming_breaker': '#e7dbe8',
    'power_transformer': '#e9c99e', 'distribution_bus': '#c6d9ce',
    'feeder_breaker': '#e2e8df', 'feeder_gantry': '#e4e9e1',
}
LABELS = {
    'SUB01-G-IN': 'Line gantry', 'SUB01-CB-IN': 'Incoming breaker',
    'SUB01-T1': 'Main transformer', 'SUB01-B1': 'Distribution bus',
    'SUB01-CB-F1': 'F1 breaker', 'SUB01-CB-F2': 'F2 breaker',
    'SUB01-G-F1': 'F1 takeoff', 'SUB01-G-F2': 'F2 takeoff',
}
LOCATION_LABELS = {
    'SUB01-G-IN': (-56, 1), 'SUB01-CB-IN': (-58, 2),
    'SUB01-T1': (-56, 22), 'SUB01-B1': (24, -21),
    'SUB01-CB-F1': (44, 9), 'SUB01-CB-F2': (36, -15),
    'SUB01-G-F1': (-40, -6), 'SUB01-G-F2': (36, 8),
}
SOURCE_TERMINAL = 'SUB01-LINE-IN'
FEEDERS = ('F1', 'F2')
PLAN = (41, 171, 802, 476)
SINGLE = (40, 711, 1400, 230)


def read_sources():
    station = json.loads((HERE/'West Hydro station network.geojson').read_text())
    township = json.loads((HERE.parent/'Maps'/'Draft 03'/'Synthoria Draft 03.geojson').read_text())
    base = {props(f)['id']:f for f in township['features'] if 'id' in props(f)}
    by_layer = {}
    for f in station['features']:
        by_layer.setdefault(props(f)['layer'], {})[props(f)['id']] = f
    equipment = by_layer['station_equipment']
    ports = by_layer['station_terminal']
    connections = by_layer['station_connection']
    if set(equipment) != set(LABELS):
        raise ValueError('The yard plan needs a label for each equipment footprint')
    upstream = {props(edge)['to_node_id']:props(edge) for edge in connections.values()}
    if len(upstream) != len(connections):
        raise ValueError('Multiple upstream paths at a station terminal')
    paths = {}
    for feeder in FEEDERS:
        cursor = f'SUB01-{feeder}-OUT'
        terminals = [cursor]
        while cursor != SOURCE_TERMINAL:
            cursor = upstream[cursor]['from_node_id']
            if cursor in terminals:
                raise ValueError('Cycle in the station electrical graph')
            terminals.append(cursor)
        order = []
        for port in reversed(terminals):
            device = props(ports[port])['equipment_id']
            if not order or order[-1] != device:
                order.append(device)
        paths[feeder] = order
    with (HERE/'feeder-customers.csv').open(newline='') as stream:
        counts = Counter(row['feeder_id'] for row in csv.DictReader(stream))
    return base, equipment, ports, connections, paths, counts


def device_color(identifier):
    if identifier.endswith('-F1'):
        return WEST
    if identifier.endswith('-F2'):
        return COMMUNITY
    if identifier == 'SUB01-T1':
        return TRANSFORMER
    return BUS if identifier == 'SUB01-B1' else SUPPLY


def asset_group(parent, asset):
    p = props(asset)
    group = node(parent,'g',data_asset_id=p['id'])
    node(group,'title').text = p['id'] + (' · '+p['label'] if p.get('label') else '')
    return group


def callout(parent, position, delta, text, color):
    x,y = position
    dx,dy = delta
    direction = 1 if dx>0 else -1
    end = (x+dx, y+dy)
    path(parent,[(x+4*direction,y),(end[0]-8*direction,end[1]),end],color,.9)
    label(parent,end[0]+4*direction,end[1]+5,text,16.5,weight='bold',fill=color,
          anchor='start' if direction==1 else 'end',halo=True)


def draw_plan(root, defs, base, equipment, ports, connections):
    x,y,w,h=PLAN
    frame(root,40,114,w+2,573,PAPER,BORDER,1)
    label(root,57,150,'Station yard plan',29,weight='bold')
    boundary = base['SYN-SUB01']
    ring = coords(boundary)[0]
    lon,lat = props(boundary)['station_center']
    # Space beyond the boundary exposes the direction of all three handoffs.
    extent = ring+[[lon-31/MX,lat-32/MY],[lon+31/MX,lat+32/MY]]
    view=View(extent,PLAN)
    cartography(root,view,655,142)
    frame(root,*PLAN,'#f0f3eb')
    clip=node(defs,'clipPath',id='station-plan-clip')
    frame(clip,*PLAN,'white')
    plot=node(root,'g',clip_path='url(#station-plan-clip)')
    view.trace(plot,boundary,'#8e997f',1.6,fill='#f1ebd9',dash='6 3')

    # External conductors are drawn only as far as the plot window. The station
    # release supplies their yard endpoints even before the base map is refreshed.
    outside = [
        ('WH-TX01',coords(base['WH-TX01-T11']),coords(ports[SOURCE_TERMINAL]),SUPPLY),
    ]
    for feeder,first in [('F1','F1-SPAN-001'),('F2','F2-SPAN-MAIN-001')]:
        end_pole = props(base[first])['to_node_id']
        outside.append((first,coords(ports[f'SUB01-{feeder}-OUT']),coords(base[end_pole]),
                        WEST if feeder=='F1' else COMMUNITY))
    for identifier,start,end,color in outside:
        g=node(plot,'g',data_asset_id=identifier)
        node(g,'title').text=identifier
        path(g,[view.point(start),view.point(end)],color,2.7)

    for identifier,f in equipment.items():
        p=props(f)
        view.trace(asset_group(plot,f),f,device_color(identifier),1.65,
                   fill=FILLS[p['equipment_type']])
    for f in connections.values():
        p=props(f)
        source=props(ports[p['from_node_id']])['equipment_id']
        target=props(ports[p['to_node_id']])['equipment_id']
        color = device_color(target)
        if source=='SUB01-T1' and target=='SUB01-B1' or p['connection_type']=='bus_section':
            color=BUS
        elif source=='SUB01-CB-IN' and target=='SUB01-T1':
            color=SUPPLY
        g=asset_group(plot,f)
        if p['connection_type'] in ('transformer_path','breaker_path'):
            view.trace(g,f,color,1.6,dash='3 2')
        else:
            view.trace(g,f,color,4.3 if p['connection_type']=='bus_section' else 2.6)
    for f in ports.values():
        g=asset_group(plot,f)
        color=device_color(props(f)['equipment_id'])
        circle(g,*view.point(coords(f)),3.3,PAPER,color,1.35)
    for identifier,delta in LOCATION_LABELS.items():
        center = props(equipment[identifier])['center_coordinates']
        callout(plot,view.point(center),delta,LABELS[identifier],device_color(identifier))
    incoming_kv=props(ports[SOURCE_TERMINAL])['nominal_kv_ll']
    f1_kv=props(ports['SUB01-F1-OUT'])['nominal_kv_ll']
    f2_kv=props(ports['SUB01-F2-OUT'])['nominal_kv_ll']
    label(plot,63,y+27,f'WH-TX01 · {incoming_kv:g} kV from northwest',17,weight='bold',fill=SUPPLY,halo=True)
    label(plot,x+w-18,y+27,f'F2 · {f2_kv:g} kV to Riverside Highway',17,weight='bold',fill=COMMUNITY,
          anchor='end',halo=True)
    label(plot,view.point(coords(ports['SUB01-F1-OUT']))[0]+28,y+h-18,f'F1 · {f1_kv:g} kV to Faux Mill',17,
          weight='bold',fill=WEST,halo=True)
    label(root,60,674,'Dashed boundary · station yard',16,fill=MUTED)
    circle(root,350,668,3.5,PAPER,BUS,1.5)
    label(root,362,674,'Electrical terminal',16,fill=MUTED)


def asset_key(root, equipment):
    left,right=864,1440
    frame(root,left,114,right-left,573,PAPER,BORDER,1)
    label(root,left+18,150,'Equipment and 3D dimensions',28,weight='bold')
    label(root,left+18,179,'Footprints are east–west × north–south, in metres.',17,fill=MUTED)
    label(root,left+18,224,'Equipment / asset ID',17,weight='bold')
    label(root,right-146,224,'Footprint (m)',17,weight='bold',anchor='end')
    label(root,right-19,224,'Height (m)',17,weight='bold',anchor='end')
    path(root,[(left+18,234),(right-19,234)],BORDER,1.2)
    order=('SUB01-G-IN','SUB01-CB-IN','SUB01-T1','SUB01-B1',
           'SUB01-CB-F1','SUB01-G-F1','SUB01-CB-F2','SUB01-G-F2')
    for i,identifier in enumerate(order):
        p=props(equipment[identifier])
        y=255+i*46
        color=device_color(identifier)
        label(root,left+18,y,LABELS[identifier],18,weight='bold',fill=color)
        label(root,left+18,y+18,identifier,15,fill=MUTED)
        label(root,right-146,y+9,
              f"{p['footprint_east_west_m']:g} × {p['footprint_north_south_m']:g}",
              19,anchor='end')
        label(root,right-19,y+9,f"{p['height_agl_m']:g}",19,anchor='end')
    path(root,[(left+18,604),(right-19,604)],BORDER,1)
    label(root,left+18,635,'Heights are above local ground.',18,fill=MUTED)
    label(root,left+18,663,'The twin records a separate attachment height for each terminal.',16,fill=MUTED)


def diagram_breaker(parent,x,y,color,closed):
    frame(parent,x-7.5,y-7.5,15,15,color if closed else PAPER,color,2)


def arrow(parent,x,y,color):
    path(parent,[(x-9,y-4.5),(x,y),(x-9,y+4.5)],color,2)


def single_line(root, paths, connections, counts, equipment):
    x,y,w,h=SINGLE
    g=node(root,'g',id='station-single-line',data_viewbox=f'{x} {y} {w} {h}',
           font_family='Times New Roman, Times, serif')
    node(g,'title').text='West Hydro electrical single-line'
    frame(g,x,y,w,h,PAPER,BORDER,1.1)
    label(g,x+17,y+36,'Electrical single-line',28,weight='bold')
    label(g,x+289,y+35,'Nominal voltages are line-to-line.',17,fill=MUTED)
    states={props(f)['equipment_id']:props(f)['default_state']
            for f in connections.values() if props(f)['connection_type']=='breaker_path'}
    if set(states.values())=={'closed'}:
        diagram_breaker(g,x+w-266,y+28,INK,True)
        label(g,x+w-249,y+34,'Breakers shown normally closed',17,fill=MUTED)
    shared=paths['F1'][:4]
    if paths['F2'][:4]!=shared or len(paths['F1'])!=6 or len(paths['F2'])!=6:
        raise ValueError('Single-line requires the common incoming chain and two feeder bays')
    gantry, incoming, transformer, bus=shared
    t1=props(equipment[transformer])
    hv=t1['high_side_nominal_kv_ll']
    lv=t1['low_side_nominal_kv_ll']
    rating=t1['nameplate_mva']
    cy=y+135
    gx,bx,tx,busx=x+112,x+346,x+564,x+758
    path(g,[(x+27,cy),(gx,cy),(bx,cy),(tx-20,cy)],SUPPLY,2.7)
    arrow(g,x+42,cy,SUPPLY)
    path(g,[(tx+20,cy),(busx,cy)],BUS,3)
    circle(g,gx,cy,5.8,PAPER,SUPPLY,2.4)
    diagram_breaker(g,bx,cy,SUPPLY,states[incoming]=='closed')
    for cx in (tx-8.5,tx+8.5):
        circle(g,cx,cy,13,'none',TRANSFORMER,2.5)
    path(g,[(busx,cy-48),(busx,cy+47)],BUS,6)
    for xx,identifier in ((gx,gantry),(bx,incoming),(tx,transformer)):
        name=f'Main transformer · {rating:g} MVA' if identifier==transformer else LABELS[identifier]
        label(g,xx,cy-42,name,20,weight='bold',anchor='middle')
        label(g,xx,cy-21,identifier,16,fill=MUTED,anchor='middle')
    label(g,gx,cy+35,f'WH-TX01 · {hv:g} kV',16,fill=SUPPLY,anchor='middle')
    label(g,tx,cy+35,f'{hv:g} / {lv:g} kV',17,fill=TRANSFORMER,anchor='middle')
    label(g,busx-16,cy-8,f'{props(equipment[bus])["nominal_kv_ll"]:g} kV bus',
          18,weight='bold',anchor='end')
    label(g,busx-16,cy+23,bus,16,fill=MUTED,anchor='end')
    brx,outx,end=x+884,x+1054,x+w-27
    for feeder, branch_y in (('F1',cy-39),('F2',cy+39)):
        br,out=paths[feeder][4:]
        color=WEST if feeder=='F1' else COMMUNITY
        path(g,[(busx,branch_y),(end,branch_y)],color,2.8)
        circle(g,busx,branch_y,3.2,BUS)
        diagram_breaker(g,brx,branch_y,color,states[br]=='closed')
        circle(g,outx,branch_y,5,PAPER,color,2)
        arrow(g,end,branch_y,color)
        label(g,brx,branch_y-15,LABELS[br],17.5,weight='bold',anchor='middle')
        label(g,brx,branch_y+24,br,15.5,fill=MUTED,anchor='middle')
        kv=props(equipment[out])['nominal_kv_ll']
        label(g,outx,branch_y-15,f'{LABELS[out]} · {kv:g} kV',17.5,weight='bold',anchor='middle')
        label(g,outx,branch_y+24,out,15.5,fill=MUTED,anchor='middle')
        if feeder=='F1':
            title,detail='Faux Mill',f"{counts[feeder]} customer · includes pump"
        else:
            title,detail='Community and highway',f"{counts[feeder]} customers · homes, gas and EV"
        label(g,end,branch_y-15,title,19,fill=color,weight='bold',anchor='end')
        label(g,end,branch_y+24,detail,16,fill=MUTED,anchor='end')
    return g


def render():
    base,equipment,ports,connections,paths,counts=read_sources()
    root=ET.Element(f'{{{NS}}}svg',{
        'width':str(WIDTH),'height':str(HEIGHT),'viewBox':f'0 0 {WIDTH} {HEIGHT}',
        'role':'img','aria-labelledby':'title desc','font-family':'Times New Roman, Times, serif'})
    node(root,'title',id='title').text='West Hydro station yard and electrical single-line'
    t1=props(equipment['SUB01-T1'])
    node(root,'desc',id='desc').text=(
        f"The northwest {t1['high_side_nominal_kv_ll']:g} kV line connects through a gantry "
        f"and incoming breaker to the {t1['nameplate_mva']:g} MVA station transformer. "
        f"A common {t1['low_side_nominal_kv_ll']:g} kV bus feeds F1 to Faux Mill and F2 "
        'to the community. The yard plan and table give the synthetic equipment dimensions.')
    defs=node(root,'defs')
    frame(root,0,0,WIDTH,HEIGHT,'#f8f8ef')
    frame(root,39,27,5,50,'#44745d')
    label(root,58,53,'West Hydro',34,weight='bold')
    label(root,59,80,'Synthoria Township',19,fill=MUTED)
    label(root,WIDTH-40,69,'Substation yard and feeder connections',43,weight='bold',anchor='end')
    path(root,[(40,96),(WIDTH-40,96)],'#9caf9f',1)
    draw_plan(root,defs,base,equipment,ports,connections)
    asset_key(root,equipment)
    single_line(root,paths,connections,counts,equipment)
    path(root,[(40,958),(WIDTH-40,958)],'#9caf9f',1)
    label(root,40,984,'West Bank service area · SYN-SUB01',17,fill=MUTED)
    label(root,WIDTH-40,984,'Synthetic station geometry · heights relative to local ground',17,fill=MUTED,anchor='end')
    return ET.ElementTree(root)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--svg-only',action='store_true')
    parser.add_argument('--pdf',action='store_true')
    parser.add_argument('--font-dir',type=Path,default=Path('/System/Library/Fonts/Supplemental'))
    parser.add_argument('--soffice',default=shutil.which('soffice') or shutil.which('libreoffice'))
    args=parser.parse_args()
    target=HERE/'West Hydro station yard.svg'
    render().write(target,encoding='utf-8',xml_declaration=True)
    if not args.svg_only:
        rasterize(target,target.with_suffix('.png'))
    if args.pdf:
        export_pdf(target,target.with_suffix('.pdf'),args.soffice,args.font_dir)
