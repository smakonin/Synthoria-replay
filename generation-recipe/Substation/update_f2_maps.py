"""Refresh the West Hydro yard and both feeder layers in the Draft 03 maps.

The editable base maps retain all other artwork. The maps' registered view
extents are in WGS84. Run with Python and lxml. PNG export additionally uses
rsvg-convert or Node.js with sharp. Pass --svg-only to skip the PNG exports.
"""
import argparse
import csv
import json
import math
import shutil
import subprocess
from copy import deepcopy
from pathlib import Path
from xml.etree import ElementTree as StdET

from lxml import etree as ET
from render_f2_service_atlas import conductor_label, conductor_title, meter_title, secondary_label
from transformer_flow_metadata import CASES, customer_flow_summary, study_records
from ds21_map_metadata import RELEASE as DS21, attach_results

HERE = Path(__file__).resolve().parent
DRAFT = HERE.parent / 'Maps' / 'Draft 03'
NS = '{http://www.w3.org/2000/svg}'
STYLE = 'f2-distribution'
MILL_STYLE = 'f1-distribution'
STATION_STYLE = 'west-hydro-yard'
EAST = 111320 * math.cos(math.radians(49.438))
NORTH = 111220
# Original map view extents, including the five georeferenced residential insets.
EXTENTS = {
    'overview': (-117.5604,49.412,-117.5224,49.4492),
    'electrical-siting': (-117.562287,49.4154,-117.5217,49.4438),
    'detailWEST': (-117.5462,49.4167,-117.5315,49.42265),
    'detailPJ': (-117.5441152715,49.4382253549,-117.5387783778,49.4402551280),
    'detailPJ-A': (-117.5438782006,49.4361000592,-117.5391976391,49.4378802105),
    'detailSN': (-117.5408547210,49.4328840211,-117.5184718054,49.4371094589),
    'detailSH': (-117.5271512482,49.4307696751,-117.5224708405,49.4325497679),
    'detailSH-A': (-117.5275914034,49.4293270905,-117.5230532746,49.4310530705),
}
PRIMARY, SECONDARY, DROP = '#285777', '#a04a26', '#126556'
PAPER, INK = '#fffef8', '#233e3a'
MILL_PRIMARY, MILL_WIRING = '#9a3d61', '#65447c'
ORDER = ('primary_span','secondary_span','service_drop','distribution_pole',
         'service_pole','distribution_transformer','service_point')


def svg(parent, name, **attrs):
    return ET.SubElement(parent, NS+name, {k.replace('_','-'):str(v) for k,v in attrs.items()})


def transformer_title(p):
    title = f"{p['id']} · {p['nameplate_kva']:g} kVA · {secondary_label(p)}"
    if 'ds21_loading' in p:
        title += f" · DS21 peak {p['ds21_loading']['peak_loading_pct']:.1f}% of rated winding current"
    return title


def mark(parent, layer, x, y, radius, width):
    if layer == 'distribution_pole':
        svg(parent,'circle',cx=f'{x:.2f}',cy=f'{y:.2f}',r=radius,fill=PAPER,stroke=PRIMARY,stroke_width=width)
        return
    if layer == 'service_point':
        svg(parent,'rect',x=f'{x-radius:.2f}',y=f'{y-radius:.2f}',width=2*radius,height=2*radius,
            fill=PAPER,stroke=DROP,stroke_width=width)
        return
    if layer == 'service_pole':
        corners = [(x,y-radius),(x+radius,y+radius),(x-radius,y+radius)]
        color, fill = SECONDARY, PAPER
    else:
        corners = [(x-radius,y),(x,y-radius),(x+radius,y),(x,y+radius)]
        color, fill = '#452c1c', '#eaad5e'
    svg(parent,'polygon',points=' '.join(f'{a:.2f},{b:.2f}' for a,b in corners),
        fill=fill,stroke=color,stroke_width=width)


def add_legend(root, township):
    g = svg(root,'g',data_role=STYLE)
    if township:
        # Add a second row in the existing key, above its attribution line.
        root.set('height','2338')
        root.set('viewBox','0 0 1960 2338')
        root.find(NS+'rect').set('height','2338')
        tail = root.find(NS+'g[@transform="translate(0 508)"]')
        for t in tail.findall(NS+'text'):
            if t.get('y') == '1771.0':
                t.set('y','1816.0')
        tail.find(NS+'rect[@y="1685.0"]').set('height','104')
        svg(g,'text',x=65,y=2268,fill=INK,font_size=19,font_weight=700).text='F2 service'
        layout=[(202,2262),(427,2262),(666,2262),(904,2262),(1161,2262),(1332,2262),(1512,2262),(1704,2262)]
    else:
        svg(g,'text',x=919,y=959,fill=INK,font_size=22,font_weight=700).text='F2 street-level symbols'
        layout=[(925,986),(1100,986),(925,1035),(1100,1035),(925,1010),(1100,1010),(925,1059),(1100,1059)]
    for (kind,name),(x,y) in zip([('primary_span','Primary span'),('secondary_span','Secondary span'),
                                 ('service_drop','Overhead drop'),('underground','Underground drop'),
                                 ('distribution_pole','Primary pole'),('distribution_transformer','Transformer'),
                                 ('service_point','Meter point'),('service_pole','Secondary pole')],layout):
        if kind in ('primary_span','secondary_span','service_drop','underground'):
            color={'primary_span':PRIMARY,'secondary_span':SECONDARY}.get(kind,DROP)
            line=svg(g,'path',d=f'M{x},{y}h24',stroke=color,stroke_width=2.5,fill='none')
            if kind=='underground':line.set('stroke-dasharray','4 3')
            if kind=='secondary_span':line.set('stroke-dasharray','2.5 2')
            offset=31
        else:
            mark(g,kind,x+6,y,5,1.5)
            offset=20
        svg(g,'text',x=x+offset,y=y+5,fill=INK,font_size=17 if township else 15).text=name


def panel_projection(root, name):
    clip=root.find('.//'+NS+'clipPath[@id="'+name+'"]/'+NS+'rect')
    x,y,w,h=[float(clip.get(k)) for k in ('x','y','width','height')]
    l,b,r,t=EXTENTS[name]
    scale=min(w/((r-l)*EAST),h/((t-b)*NORTH))
    def project(point):
        return (x+w/2+(point[0]-(l+r)/2)*EAST*scale,
                y+h/2-(point[1]-(b+t)/2)*NORTH*scale)
    return project, (x,y,w,h)


def draw_panel(root, group, name, features):
    project, (x,y,w,h) = panel_projection(root, name)

    overlay=ET.Element(NS+'g',{'data-role':STYLE})
    broad = name in ('overview','electrical-siting','detailWEST')
    if broad:
        # Keep the station symbols and labels. Both old schematic feeders and
        # their white casing are replaced by the two physical network overlays.
        for i,e in enumerate(list(group)):
            if e.tag==NS+'path' and e.get('stroke') in ('#254e83',MILL_PRIMARY):
                e.set('display','none')
                if i and group[i-1].get('stroke')=='#fffdf3' and group[i-1].get('d')==e.get('d'):
                    group[i-1].set('display','none')
            elif e.tag==NS+'circle' and e.get('fill')=='#254e83':
                e.set('display','none')
        anchor=next(e for e in group if e.tag==NS+'path' and e.get('fill')=='#eed28f')
    else:
        anchor=next(e for e in group if e.tag==NS+'text')
    group.insert(group.index(anchor),overlay)
    street = None if broad else 'F2-'+name.removeprefix('detail')
    for layer in ORDER:
        for f in features.get(layer,[]):
            p=f['properties']
            # Each housing inset draws parcels for only its named street.
            # Keep the incoming primary network but omit other streets' services.
            if street and layer not in ('distribution_pole','primary_span') and p.get('branch_id')!=street:
                continue
            geom=f['geometry']
            raw=geom['coordinates']
            pts=list(map(project,raw if geom['type']=='LineString' else [raw]))
            xs,ys=zip(*pts)
            if max(xs)<x-5 or min(xs)>x+w+5 or max(ys)<y-5 or min(ys)>y+h+5:
                continue
            if geom['type']=='LineString':
                color={'primary_span':PRIMARY,'secondary_span':SECONDARY,'service_drop':DROP}[layer]
                widths=(1.85,1.0,.82) if broad else (2.0,1.65,1.5)
                # The secondary conductor can use the same supports as the primary.
                # A dashed stroke keeps both visible in the registered street view.
                dash = ('2.5 2' if layer=='secondary_span' else
                        '3 2' if p.get('installation')=='underground' else None)
                el=svg(overlay,'polyline',points=' '.join(f'{a:.2f},{b:.2f}' for a,b in pts),
                       fill='none',stroke=color,stroke_width=widths[ORDER.index(layer)],
                       stroke_linecap='round',stroke_linejoin='round')
                if dash:el.set('stroke-dasharray',dash)
            else:
                radii=(1.35,1.5,2.7,.95) if broad else (2.4,2.5,4.1,1.8)
                mark(overlay,layer,*pts[0],radii[ORDER.index(layer)-3],.75 if broad else 1.05)
                el=overlay[-1]
            el.set('data-asset-id',p['id'])
            if layer in ('primary_span','secondary_span','service_drop'):
                title=conductor_title(p)
            elif layer=='distribution_transformer':
                title=transformer_title(p)
            elif layer=='service_point':
                title=meter_title(p)
            else:
                title=p['id']
            svg(el,'title').text=title


def mill_symbol(parent, layer, x, y, size, pump=False):
    if layer == 'distribution_pole':
        return svg(parent,'circle',cx=f'{x:.2f}',cy=f'{y:.2f}',r=size,
                   fill=PAPER,stroke=MILL_PRIMARY,stroke_width=1)
    if layer in ('distribution_transformer','service_point'):
        mark(parent,layer,x,y,size,1.05)
        return parent[-1]
    if pump:
        pts=((x,y-size),(x+size,y+size),(x-size,y+size))
        return svg(parent,'polygon',points=' '.join(f'{a:.2f},{b:.2f}' for a,b in pts),
                   fill=MILL_WIRING,stroke=PAPER,stroke_width=.65)
    return svg(parent,'circle',cx=f'{x:.2f}',cy=f'{y:.2f}',r=size,
               fill=MILL_WIRING if layer=='customer_load' else PAPER,stroke=MILL_WIRING,stroke_width=.8)


def draw_mill(root, group, name, layers):
    project, _ = panel_projection(root,name)
    overlay=ET.Element(NS+'g',{'data-role':MILL_STYLE})
    anchor=group.find(NS+'path[@fill="#eed28f"]')
    group.insert(group.index(anchor),overlay)
    line_styles={
        'primary_span':(MILL_PRIMARY,2.4,None),
        'primary_cable':(MILL_PRIMARY,1.9,'2 1.6'),
        'service_drop':(DROP,1.6,'3 1.5'),
        'customer_circuit':(MILL_WIRING,1.65,'3 1.4'),
    }
    for layer,(color,width,dash) in line_styles.items():
        for feat in layers[layer]:
            coords=map(project,feat['geometry']['coordinates'])
            el=svg(overlay,'polyline',points=' '.join(f'{a:.2f},{b:.2f}' for a,b in coords),
                   fill='none',stroke=color,stroke_width=width,
                   stroke_linecap='round',stroke_linejoin='round')
            if dash:el.set('stroke-dasharray',dash)
            asset=feat['properties']['id']
            el.set('data-asset-id',asset)
            svg(el,'title').text=(conductor_title(feat['properties'])
                                  if layer!='customer_circuit' else asset)
    sizes={'distribution_pole':1.95,'customer_switchgear':1.45,'customer_load':1.9,
           'distribution_transformer':3.25,'service_point':2.2}
    for layer,radius in sizes.items():
        for feat in layers[layer]:
            p=feat['properties']
            x,y=project(feat['geometry']['coordinates'])
            pump=p.get('equipment_id')=='MILL-PUMP01'
            el=mill_symbol(overlay,layer,x,y,3.2 if pump else radius,pump)
            el.set('data-asset-id',p['id'])
            title=p['id']
            if layer=='service_point':
                title+=' · '+meter_title(p)
            if layer=='distribution_transformer':
                title=transformer_title(p)
            svg(el,'title').text=title
            if pump and name in ('detailWEST','electrical-siting'):
                dx,dy=(15,-19) if name=='detailWEST' else (15,-27)
                svg(overlay,'path',d=f'M{x+1:.2f},{y-3:.2f}l{dx},{dy}h6',
                    fill='none',stroke=MILL_WIRING,stroke_width=.85)
                svg(overlay,'text',x=f'{x+dx+10:.2f}',y=f'{y+dy:.2f}',font_size=12,
                    font_weight=700,fill=MILL_WIRING,stroke=PAPER,stroke_width=2.8,
                    paint_order='stroke').text='Mill pump'


def add_mill_key(root,township):
    key=svg(root,'g',data_role=MILL_STYLE)
    for label in root.iter(NS+'text'):
        if label.text in ('F1  Faux Mill','F1 · Faux Mill'):
            line=label.getprevious()
            if line is not None and line.tag==NS+'path':
                line.attrib.pop('stroke-dasharray',None)
    if township:
        root.set('height','2380')
        root.set('viewBox','0 0 1960 2380')
        root.find(NS+'rect').set('height','2380')
        tail=root.find(NS+'g[@transform="translate(0 508)"]')
        tail.find(NS+'rect[@y="1685.0"]').set('height','146')
        for t in tail.findall(NS+'text'):
            if (t.text or '').startswith(('Selected road and river geometry','Woodland place names')):
                t.set('y','1858.0')
        svg(key,'text',x=65,y=2310,fill=INK,font_size=19,font_weight=700).text='F1 mill service'
        placements=[(276,2304),(562,2304),(904,2304),(1182,2304),(1580,2304)]
    else:
        # Use the dedicated F1 portion of the existing sidebar.
        for t in root.findall(NS+'text'):
            if t.get('y')=='444.00':
                t.text='One billing meter · SYN-M-MILL01'
            if t.get('y')=='471.00':
                t.text='Mill operations and river pumping'
        placements=[(925,502),(1074,502),(925,530),(1074,530),(925,554)]
    symbols=[('distribution_pole','Primary pole'),('distribution_transformer','Mill transformer'),
             ('service_point','Billing meter'),('customer_circuit','Mill-owned cable'),('customer_load','Pump terminal')]
    for (layer,label),(x,y) in zip(symbols,placements):
        if layer=='customer_circuit':
            svg(key,'path',d=f'M{x-5},{y}h18',fill='none',stroke=MILL_WIRING,stroke_width=2,
                stroke_dasharray='3 1.4')
        else:
            mill_symbol(key,layer,x+3,y,4.2,layer=='customer_load')
        svg(key,'text',x=x+18,y=y+5,fill=INK,font_size=17 if township else 15).text=label


def svg_path(points, project, close=False):
    pixels=(project(pt) for pt in points)
    return 'M'+' '.join(f'{x:.2f},{y:.2f}' for x,y in pixels)+('Z' if close else '')


def draw_station(root, group, panel, yard, incoming):
    project,_=panel_projection(root,panel)
    # Keep the existing tower illustrations and update their line and casing.
    line=group.find(NS+'path[@stroke="#5d4967"]')
    casing=line.getprevious()
    if casing.get('d')!=line.get('d'):
        raise ValueError(f'Unmatched transmission casing in {panel}')
    route=svg_path(incoming['geometry']['coordinates'],project)
    casing.set('d',route)
    line.set('d',route)
    line.set('data-asset-id',incoming['properties']['id'])

    boundary=group.find(NS+'path[@fill="#eed28f"]')
    boundary.set('fill-opacity','.35')
    # The old centred badge is larger than the yard on this scale. Show its
    # equipment in place and retain the original station name and leader.
    for item in group:
        if item.tag==NS+'circle' and item.get('fill') in ('#77572c','#745421'):
            item.set('display','none')
        elif item.tag==NS+'text' and item.text=='S':
            item.set('display','none')
    overlay=ET.Element(NS+'g',{'data-role':STATION_STYLE})
    group.insert(group.index(boundary)+1,overlay)
    fills={'power_transformer':'#d6a85d','incoming_breaker':'#527777','feeder_breaker':'#527777',
           'distribution_bus':'#394d4a'}
    for kind in ('Polygon','LineString','Point'):
        for feature in yard['features']:
            geometry=feature['geometry']
            if geometry['type']!=kind:
                continue
            p=feature['properties']
            coords=geometry['coordinates']
            if kind=='Polygon':
                el=svg(overlay,'path',d=svg_path(coords[0],project,True),
                       fill=fills.get(p.get('equipment_type'),'#a5b7ab'),stroke='#394d4a',stroke_width='.35')
            elif kind=='LineString':
                color={'F1':MILL_PRIMARY,'F2':PRIMARY}.get(p.get('feeder_id'),'#4d605a')
                el=svg(overlay,'path',d=svg_path(coords,project),fill='none',stroke=color,stroke_width='.6')
                if p.get('render_role')=='internal_device_link':
                    el.set('display','none')
            else:
                x,y=project(coords)
                el=svg(overlay,'circle',cx=f'{x:.2f}',cy=f'{y:.2f}',r='.36',fill='#233e3a')
            el.set('data-asset-id',p['id'])
            svg(el,'title').text=p['id']


def add_station_diagram(root, diagram, township):
    x,y,w,h=map(float,diagram.get('data-viewbox').split())
    left,top,width=(45,2354,1868) if township else (35,1088,1230)
    scale=width/w
    footer=round(top+h*scale+34)
    canvas_height=footer+24
    root.set('height',str(canvas_height))
    root.set('viewBox',f'0 0 {root.get("width")} {canvas_height}')
    root.find(NS+'rect').set('height',str(canvas_height))
    layer=svg(root,'g',data_role=STATION_STYLE,
              transform=f'translate({left} {top}) scale({scale:.8f}) translate({-x} {-y})')
    layer.append(deepcopy(diagram))
    if township:
        tail=root.find(NS+'g[@transform="translate(0 508)"]')
        for label in tail.findall(NS+'text'):
            if (label.text or '').startswith(('Selected road and river geometry','Woodland place names')):
                label.set('y',str(footer-508))
    else:
        for label in root.findall(NS+'text'):
            if (label.text or '').startswith('Public roads and rivers'):
                label.set('y',str(footer))
            if label.get('y')=='259.00':
                label.text='The incoming line meets the yard'
            if label.get('y')=='286.00':
                label.text='at the northwest gantry. The station'
            if label.get('y')=='313.00':
                label.text='diagram below follows both feeders.'


def add_transformer_schedule(root, networks, yard):
    transformers = [f['properties'] for feeder in networks.values()
                    for f in feeder['distribution_transformer']]
    streets = {'Hemlock': ('F2-PJ','F2-PJ-A'),
               'Willowbank': ('F2-SH','F2-SH-A'), 'Alderbank': ('F2-SN',)}
    groups = {name: sorted((p for p in transformers if p['branch_id'] in branches),
                           key=lambda p:p['id']) for name,branches in streets.items()}
    facility_names = {'SYN-MILL01': 'Faux Mill', 'SYN-GAS01': 'Grasshoppers',
                      'SYN-EV01': 'Public EV lot'}
    groups['Dedicated services'] = [p for cid in facility_names for p in transformers
                                    if p['customer_ids'] == [cid]]
    if sum(map(len,groups.values())) != len(transformers):
        raise ValueError('Every service transformer must appear in the overview schedule')
    attribution = next(t for t in root.findall(NS+'text')
                       if (t.text or '').startswith('Public roads and rivers'))
    y = int(attribution.get('y'))-12
    h = 272
    g = svg(root,'g',data_role=STYLE,font_family='Times New Roman, Times, serif')
    svg(g,'rect',x=35,y=y,width=1230,height=h,fill=PAPER,stroke='#aabaac',stroke_width=1)
    svg(g,'text',x=53,y=y+33,font_size=27,font_weight=700,fill=INK).text='Service transformer ratings'
    chronological = all('ds21_loading' in p for p in transformers)
    control = next(f['properties']['voltage_control'] for f in yard['features']
                   if f['properties'].get('equipment_type') == 'power_transformer')
    svg(g,'text',x=53,y=y+58,font_size=17,fill='#465c57').text=(
        f"Previous → installed kVA / peak winding current (% of rating), 2015–2017. "
        f"T1 bus target {control['setpoint_v_on_120_base']:.2f} V ±{control['half_band_v']:.2f} V on a 120 V base."
        if chronological else 'Nameplates are for the complete transformer or bank. Service voltages are line-to-neutral / line-to-line.')
    def rating(p):
        name = f"{p['nameplate_kva']:g} kVA"
        if 'ds21_replacement' in p:
            name = f"{p['ds21_replacement']['previous_kva']:g}→" + name
        return name + f" / {p['ds21_loading']['peak_loading_pct']:.1f}%" if chronological else name
    for i,(name,assets) in enumerate(groups.items()):
        x=55+i*306
        svg(g,'text',x=x,y=y+94,font_size=21,font_weight=700,fill=INK).text=name
        if name in streets:
            voltages={secondary_label(p) for p in assets}
            if len(voltages)!=1:
                raise ValueError(f'Expected a common residential service voltage in {name}')
            svg(g,'text',x=x,y=y+117,font_size=15.5,fill='#465c57').text=voltages.pop()+' · single-phase'
            for j,p in enumerate(assets):
                row=y+145+j*21
                item=svg(g,'g',data_transformer_id=p['id'])
                svg(item,'text',x=x,y=row,font_size=16,fill=INK).text=p['id']
                svg(item,'text',x=x+258,y=row,font_size=17,text_anchor='end',font_weight=700,
                    fill=INK).text=rating(p)
        else:
            for j,p in enumerate(assets):
                row=y+125+j*49
                item=svg(g,'g',data_transformer_id=p['id'])
                svg(item,'text',x=x,y=row,font_size=17,font_weight=700,fill=INK).text=facility_names[p['customer_ids'][0]]
                svg(item,'text',x=x+258,y=row,font_size=17,font_weight=700,text_anchor='end',
                    fill=INK).text=rating(p)
                svg(item,'text',x=x,y=row+20,font_size=15.5,fill='#465c57').text=f"{p['id']} · {secondary_label(p)}"
    footer = y+h+33
    attribution.set('y',str(footer))
    root.set('height',str(footer+24))
    root.set('viewBox',f'0 0 {root.get("width")} {footer+24}')
    root.find(NS+'rect').set('height',str(footer+24))


def add_conductor_results(root, networks):
    attribution=next(t for t in root.findall(NS+'text')
                     if (t.text or '').startswith('Public roads and rivers'))
    y=int(attribution.get('y'))-12
    h=302
    g=svg(root,'g',data_role=STYLE,font_family='Times New Roman, Times, serif')
    svg(g,'rect',x=35,y=y,width=1230,height=h,fill=PAPER,stroke='#aabaac',stroke_width=1)
    svg(g,'text',x=53,y=y+32,font_size=27,font_weight=700,fill=INK).text='Conductor loading and meter voltage'
    svg(g,'text',x=53,y=y+56,font_size=16.5,fill='#465c57').text=(
        'Feeder takeoff to meter · simultaneous design imports · fixed 24.94 kV supply and ideal service transformers')
    columns=[('Feeder',54),('Meters',270),('Circuit length¹',440),('Peak loading²',632),
             ('Largest meter drop',869),('Line loss',1044),('Export rise³',1229)]
    for i,(title,x) in enumerate(columns):
        svg(g,'text',x=x,y=y+92,font_size=17,text_anchor='end' if i else 'start',
            font_weight=700,fill=INK).text=title
    svg(g,'path',d=f'M53,{y+100}H1240',stroke='#bac7bd',stroke_width=1)
    for j,fid in enumerate(('F1','F2')):
        layers=networks[fid]
        segments=[item['properties'] for layer in ('primary_span','primary_cable','secondary_span','service_drop')
                  for item in layers.get(layer,())]
        meters=[item['properties'] for item in layers['service_point']]
        worst=max(meters,key=lambda m:m['import_drop_pct'])
        values=[fid+(' · Faux Mill' if fid=='F1' else ' · Community'),str(len(meters)),
                f"{sum(p['electrical_length_m'] for p in segments)/1000:.2f} km",
                f"{max(p['peak_loading_pct'] for p in segments):.1f}%",
                f"{worst['customer_id'].removeprefix('SYN-')} · {worst['import_drop_pct']:.2f}%",
                f"{sum(p['import_loss_kw'] for p in segments):.2f} kW",
                f"{max(m['export_rise_pct'] for m in meters):.2f}%"]
        for i,(value,(_,x)) in enumerate(zip(values,columns)):
            svg(g,'text',x=x,y=y+124+j*25,font_size=17.5,text_anchor='end' if i else 'start',
                fill=INK,font_weight=700 if not i else 400).text=value
    svg(g,'text',x=54,y=y+178,font_size=15,fill='#465c57').text=(
        '¹ One-way electrical lengths, each segment once.   ² Highest phase or neutral loading across cases.   '
        '³ Highest meter rise in the separate PV and battery export case.')
    svg(g,'path',d=f'M53,{y+192}H1240',stroke='#bac7bd',stroke_width=1)
    def sizes(features):
        by_ampacity={conductor_label(f['properties']):
                     f['properties']['parallel_sets']*f['properties']['ampacity_per_set_a']
                     for f in features}
        return ', '.join(sorted(by_ampacity,key=by_ampacity.get))
    lines=[
        ('Overhead primary', sizes(networks['F1']['primary_span']+networks['F2']['primary_span'])),
        ('Overhead secondary', sizes(networks['F2']['secondary_span']+
             [f for f in networks['F2']['service_drop'] if f['properties'].get('installation')=='overhead'])),
        ('Buried circuits', 'Primary · '+sizes(networks['F1']['primary_cable'])+'    |    Secondary · '+
             sizes(networks['F1']['service_drop']+[f for f in networks['F2']['service_drop']
                   if f['properties'].get('installation')=='underground']))]
    for i,(role,values) in enumerate(lines):
        svg(g,'text',x=54,y=y+220+29*i,font_size=17,font_weight=700,fill=INK).text=role
        svg(g,'text',x=240,y=y+220+29*i,font_size=17,fill=INK).text=values
    footer=y+h+33
    attribution.set('y',str(footer))
    root.set('height',str(footer+24))
    root.set('viewBox',f'0 0 {root.get("width")} {footer+24}')
    root.find(NS+'rect').set('height',str(footer+24))


def update_artwork(path,networks,township,yard,incoming,diagram):
    tree=ET.parse(str(path))
    root=tree.getroot()
    for g in list(root.iter(NS+'g')):
        if g.get('data-role') in (STYLE,MILL_STYLE,STATION_STYLE):g.getparent().remove(g)
    for g in list(root.iter(NS+'g')):
        name=g.get('clip-path','')[5:-1]
        if name in EXTENTS:draw_panel(root,g,name,networks['F2'])
        if name in ('overview','detailWEST','electrical-siting'):
            draw_mill(root,g,name,networks['F1'])
            draw_station(root,g,name,yard,incoming)
    add_legend(root,township)
    add_mill_key(root,township)
    add_station_diagram(root,diagram,township)
    facilities = root.find(NS+'g[@id="facility-atlas-details"]')
    if township and facilities is not None:
        height = max(int(root.get('height')), int(facilities.get('data-bottom')))
        root.set('height', str(height))
        root.set('viewBox', f'0 0 {root.get("width")} {height}')
        root.find(NS+'rect').set('height', str(height))
    if not township:
        add_transformer_schedule(root,networks,yard)
        add_conductor_results(root,networks)
    desc=root.find(NS+'desc')
    note=' F2 distribution poles, transformers and individual service connections appear in the map and street insets.'
    if desc is not None and note not in (desc.text or ''):
        desc.text=(desc.text or '')+note
    mill_note=' F1 supplies the mill transformer and billing meter. Mill-owned cables connect the plant and river pump downstream of that meter.'
    if desc is not None and mill_note not in desc.text:
        desc.text+=mill_note
    station_note=' The yard plan and electrical single-line trace the incoming line through the station transformer and common bus to separate F1 and F2 breakers and takeoffs.'
    if desc is not None and station_note not in desc.text:
        desc.text+=station_note
    if not township:
        root.set('aria-label','West Hydro service map with conductor loading, voltage drop and line losses on both feeders.'+mill_note+station_note)
    tree.write(str(path),encoding='UTF-8',xml_declaration=True)


def png(path,density):
    if binary:=shutil.which('rsvg-convert'):
        subprocess.run([binary,'-z',str(density/72),'-o',str(path.with_suffix('.png')),str(path)],check=True)
    else:
        script=("require('sharp')(process.argv[1],{density:Number(process.argv[3]),limitInputPixels:false})"
                ".png().toFile(process.argv[2]).catch(e=>{console.error(e);process.exitCode=1})")
        subprocess.run(['node','-e',script,str(path),str(path.with_suffix('.png')),str(density)],check=True)


def connect_transmission(line, tower, terminal):
    """Terminate the existing mapped line on the new gantry and retain all towers."""
    points=line['geometry']['coordinates']
    if points[-2]!=tower['geometry']['coordinates']:
        raise ValueError('Transmission route must pass through its last listed tower before the station')
    points[-1]=terminal['coordinates']
    def horizontal_length(a,b):
        return math.hypot((b[0]-a[0])*EAST,(b[1]-a[1])*NORTH)
    origin='WH-TX01-NW-BOUNDARY'
    p=line['properties']
    p.update(from_node_id=origin,source_node={'id':origin,'coordinates':points[0],
             'role':'northwest map boundary'},to_node_id=terminal['id'],
             receiving_terminal_id=terminal['id'],receiving_equipment_id=terminal['equipment_id'],
             nominal_kv_ll=terminal['nominal_kv_ll'],
             to_attachment_height_agl_m=terminal['attachment_height_agl_m'],
             mapped_length_m=round(sum(horizontal_length(a,b) for a,b in zip(points,points[1:])),1))
    # The last span is a segment of WH-TX01, not a second electrical edge.
    tower['properties']['attachment_height_agl_m']=18.0
    tower['properties']['height_basis']='Synthetic line attachment for the span into the station'
    p['receiving_span']={'from_tower_id':tower['properties']['id'],'to_terminal_id':terminal['id'],
        'nominal_kv_ll':terminal['nominal_kv_ll'],
        'from_attachment_height_agl_m':tower['properties']['attachment_height_agl_m'],
        'to_attachment_height_agl_m':terminal['attachment_height_agl_m'],
        'horizontal_length_m':round(horizontal_length(*points[-2:]),2)}


def update_geography(ds21=None):
    released=[]
    networks={}
    connections={}
    sources = {f'{feeder} distribution network.geojson':
               json.loads((HERE/f'{feeder} distribution network.geojson').read_text())
               for feeder in ('F1','F2')}
    yard_name = 'West Hydro station network.geojson'
    yard = json.loads((HERE/yard_name).read_text())
    if ds21 is not None:
        record = attach_results(ds21, [*sources.values(), yard])
    for name, source in [*sources.items(), (yard_name,yard)]:
        if ds21 is not None or 'ds21_network_study' in source:
            if ds21 is None:
                source.pop('ds21_network_study',None)
                for feature in source['features']:
                    for field in ('ds21_loading','ds21_voltage','ds21_replacement'):
                        feature['properties'].pop(field,None)
            (HERE/name).write_text(json.dumps(source,indent=2,ensure_ascii=False)+'\n')
    for feeder in ('F1','F2'):
        assets=sources[f'{feeder} distribution network.geojson']['features']
        networks[feeder]={}
        for f in assets:
            networks[feeder].setdefault(f['properties']['layer'],[]).append(f)
        released.extend(assets)
        with (HERE/f'{feeder} service connections.csv').open(newline='') as source:
            for row in csv.DictReader(source):
                cid=row['customer_id']
                if cid in connections or row['feeder_id']!=feeder:
                    raise ValueError(f'Conflicting feeder assignment for {cid}')
                connections[cid]=row

    # Join the electrical terminal to the existing pump and intake. Those
    # hydraulic assets stay in their original layers and retain the water meter.
    pump=next(f['properties'] for f in networks['F1']['customer_load']
              if f['properties'].get('equipment_id')=='MILL-PUMP01')
    transformers={f['properties']['id']:f['properties'] for layers in networks.values()
                  for f in layers['distribution_transformer']}
    service_points={f['properties']['id']:f['properties'] for layers in networks.values()
                    for f in layers['service_point']}
    motor_cable=next(f['properties'] for f in networks['F1']['customer_circuit']
                     if f['properties']['to_node_id']==pump['id'])
    geography=DRAFT/'Synthoria Draft 03.geojson'
    base=json.loads(geography.read_text())
    if ds21 is None and 'ds21_network_study' in base:
        del base['ds21_network_study']
        for feature in base['features']:
            feature['properties'].pop('ds21_voltage',None)
    interfaces=yard['interfaces']
    station_id=yard['station_id']
    station_layers={f['properties']['layer'] for f in yard['features']}
    remaining=[f for f in base['features'] if f['properties']['layer'] not in
               networks.get(f['properties'].get('feeder_id'),{}) and not
               (f['properties'].get('station_id')==station_id and f['properties']['layer'] in station_layers)]
    items={f['properties']['id']:f for f in remaining if 'id' in f['properties']}
    station=items[station_id]['properties']
    station['electrical_design']=yard['electrical_design']
    station['sizing_record']=yard['sizing_record']
    station['transformer_operating_record']=yard['transformer_flow_records']['transformer_results']
    incoming=items[station['incoming_transmission_id']]
    receiving=interfaces[incoming['properties']['id']]
    connect_transmission(incoming,items[incoming['properties']['tower_ids'][-1]],receiving)
    equipment=[f['properties'] for f in yard['features'] if f['properties']['layer']=='station_equipment']
    station['incoming_terminal_id']=receiving['id']
    for field,kind in [('incoming_breaker_id','incoming_breaker'),('power_transformer_id','power_transformer'),
                       ('distribution_bus_id','distribution_bus')]:
        matches=[p['id'] for p in equipment if p['equipment_type']==kind]
        if len(matches)!=1:
            raise ValueError(f'The station requires exactly one {kind}')
        station[field]=matches[0]
    station['feeder_breaker_ids']={p['feeder_id']:p['id'] for p in equipment if p['equipment_type']=='feeder_breaker'}
    station['feeder_takeoff_node_ids']={feeder:interfaces[feeder]['id'] for feeder in networks}
    station['feeder_takeoff_span_ids']={feeder:interfaces[feeder]['external_asset_id'] for feeder in networks}
    for feeder,layers in networks.items():
        port=interfaces[feeder]
        spans=[s for s in layers['primary_span'] if s['properties']['from_node_id']==port['id']]
        if (len(spans)!=1 or spans[0]['properties']['id']!=port['external_asset_id'] or
                spans[0]['geometry']['coordinates'][0]!=port['coordinates'] or
                spans[0]['properties']['from_attachment_height_agl_m']!=port['attachment_height_agl_m']):
            raise ValueError(f'Rebuild {feeder} with the current station takeoff before updating the maps')
        guide=items[feeder]['properties']
        guide.update(source_terminal_id=port['id'],nominal_kv_ll=port['nominal_kv_ll'],
                     geometry_role='Station-centred planning guide; primary spans carry the physical takeoff')
    for f in remaining:
        p=f['properties']
        if p['layer']=='schematic_feeder' and p.get('feeder_id') in networks:
            p['nominal_kv_ll']=interfaces[p['feeder_id']]['nominal_kv_ll']
        if p.get('id')==pump['equipment_id']:
            p.update(electric_meter_id=pump['meter_id'],electric_load_id=pump['id'],
                     electric_service_point_id=pump['service_point_id'],electric_circuit_id=motor_cable['id'],
                     electric_controller_id=motor_cable['from_node_id'])
        if p.get('id')==pump['water_intake_id']:
            p.update(pump_id=pump['equipment_id'],pump_electric_load_id=pump['id'],
                     pump_electric_meter_id=pump['meter_id'])
        if p['layer'] not in ('home','facility'):continue
        key=p.get('home_id',p.get('id'))
        if key not in connections:continue
        r=connections[key]
        for field in ('service_point_id','service_drop_id','transformer_id'):p[field]=r[field]
        transformer=transformers[r['transformer_id']]
        p['transformer_nameplate_kva']=transformer['nameplate_kva']
        for field in ('secondary_voltage_ll_v','secondary_voltage_ln_v','secondary_phases','secondary_wires','secondary_connection'):
            p[field]=transformer[field]
        p['meter_study_record']=r['meter_study_record']
        summary=customer_flow_summary(service_points[r['service_point_id']])
        if ds21 is not None:
            summary['ds21_voltage'] = service_points[r['service_point_id']]['ds21_voltage']
        p.update(summary)
        if p['layer']=='home':
            building=items[r['building_id']]['properties']
            if building['layer']!='residential_building' or p['building_id']!=r['building_id']:
                raise ValueError(f"{key}: transformer study references the wrong building")
            building.update(electric_meter_id=r['meter_id'],service_point_id=r['service_point_id'],
                            transformer_id=r['transformer_id'],transformer_nameplate_kva=transformer['nameplate_kva'],**summary)
        for field in ('import_drop_pct','export_rise_pct','import_allocated_loss_kw','export_allocated_loss_kw'):
            p[field]=float(r[field])
        if p['layer']=='facility':p['electric_meter_id']=r['meter_id']
        if key==pump['customer_id']:p['pump_electric_load_id']=pump['id']
    base['features']=remaining+released+yard['features']
    if ds21 is not None:
        base['ds21_network_study'] = record
    base['feeder_conductor_study']={
        'scope':'Conductor-only voltages and resistive losses from the 24.94 kV takeoffs to the billing meters',
        'segment_schedule':'../../Substation/feeder-conductors.csv',
        'meter_schedule':'../../Substation/meter-voltage-loss.csv',
        'summary':'../../Substation/feeder-conductor-summary.json',
        'operating_points':['import','export','station_peak','f2_peak'],
    }
    base['transformer_flow_study']={
        'scope':'Incoming station supply to customer billing meters, including station and service '
                'transformer losses, feeder conductor losses, and the station tap operating point',
        **study_records('../../Substation/'), 'operating_points':list(CASES),
    }
    note=' The F1 distribution assets link the mill billing meter to its plant and river pump circuits.'
    if note not in base['description']:base['description']+=note
    note=' The West Hydro yard connects the transmission line to the station transformer, common distribution bus and separate F1 and F2 feeder breakers.'
    if note not in base['description']:base['description']+=note
    registry=HERE/'feeder-customers.csv'
    with registry.open(newline='') as handle:
        reader=csv.DictReader(handle)
        fields=reader.fieldnames
        rows=list(reader)
    if {r['customer_id'] for r in rows}!=set(connections) or len(rows)!=len(connections):
        raise ValueError('Station register must have one row per F1 and F2 billing service')
    for row in rows:
        service=connections[row['customer_id']]
        if row['feeder_id']!=service['feeder_id']:
            raise ValueError(f"Register and service map disagree for {row['customer_id']}")
        row['electric_meter_id']=service['meter_id']
    with registry.open('w',newline='') as handle:
        writer=csv.DictWriter(handle,fieldnames=fields,lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    geography.write_text(json.dumps(base,ensure_ascii=False,separators=(',',':'))+'\n')
    return networks,yard,incoming


def main(vector_only,ds21=None):
    networks,yard,incoming=update_geography(ds21)
    from render_station_yard import render
    detail=render().getroot().find('.//'+NS+'g[@id="station-single-line"]')
    if detail is None:
        raise ValueError('The station drawing must supply its electrical single-line')
    diagram=ET.fromstring(StdET.tostring(detail,encoding='utf-8'))
    maps=[(DRAFT/'Synthoria 2D Draft 03.svg',True,145),(HERE/'West Hydro service map.svg',False,135)]
    for path,township,density in maps:
        update_artwork(path,networks,township,yard,incoming,diagram)
        if not vector_only:png(path,density)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--svg-only',action='store_true')
    checks=parser.add_mutually_exclusive_group()
    checks.add_argument('--ds21-release',type=Path,help='read model-matched chronological loading and voltage checks here')
    checks.add_argument('--static-only',action='store_true',help='regenerate static study maps before a new chronological run')
    parser.add_argument('--pdf',action='store_true',help='also export the West Hydro feeder overview as a vector PDF')
    parser.add_argument('--font-dir',type=Path,default=Path('/System/Library/Fonts/Supplemental'),
                        help='directory containing Times New Roman fonts for PDF export')
    parser.add_argument('--soffice',default=shutil.which('soffice') or shutil.which('libreoffice'))
    args=parser.parse_args()
    ds21 = args.ds21_release or (DS21 if DS21.exists() and not args.static_only else None)
    main(args.svg_only,ds21)
    if args.pdf:
        from render_f2_service_atlas import export_pdf
        path=HERE/'West Hydro service map.svg'
        export_pdf(path,path.with_suffix('.pdf'),args.soffice,args.font_dir)
