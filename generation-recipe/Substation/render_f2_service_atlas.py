"""Render the F2 street-level atlas from the project GeoJSON and service register.

Run python3 Substation/render_f2_service_atlas.py from any directory. SVG generation
uses the standard library. PNG export uses rsvg-convert or Node.js with sharp.
To export just the vector artwork, pass --svg-only. Install Times New Roman for
consistent text metrics and appearance when rasterizing. Add --pdf to export a
searchable vector PDF with LibreOffice Draw. Use --font-dir for the directory
containing Times New Roman regular and bold, and --soffice when the executable
is outside PATH. --svg-only --pdf exports SVG and PDF without requiring sharp.
"""

import argparse
import csv
import json
import math
import os
import shutil
import tempfile
from copy import deepcopy
import subprocess
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

HERE = Path(__file__).resolve().parent
WIDTH, HEIGHT = 1800, 1596
CARD_W, CARD_H = 850, 446
INK = "#233e3a"
MUTED = "#465c57"
PRIMARY = "#285777"
SECONDARY = "#a04a26"
DROP = "#126556"
PAPER = "#fffef8"
FILL = "#d2e1d8"
NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", NS)
MX = 111320 * math.cos(math.radians(49.438))
MY = 111220
PANELS = [
    ("ST-PJ", "Hemlock", "North street"),
    ("ST-PJ-A", "Hemlock", "South street"),
    ("ST-SH", "Willowbank", "North street"),
    ("ST-SH-A", "Willowbank", "South street"),
    ("ST-SN", "Alderbank", "Residential street"),
    (None, "Riverside Highway", "Grasshoppers and public EV charging"),
]


def node(parent, tag, **attributes):
    attrs = {k.replace("_", "-"): str(v) for k, v in attributes.items() if v is not None}
    return ET.SubElement(parent, f"{{{NS}}}{tag}", attrs)


def label(parent, x, y, value, size, *, weight="normal", fill=INK, anchor="start", halo=False):
    attrs = dict(x=round(x, 2), y=round(y, 2), fill=fill, font_size=size,
                 font_weight=weight, text_anchor=anchor)
    if halo:
        attrs.update(stroke=PAPER, stroke_width=3.6, paint_order="stroke", stroke_linejoin="round")
    node(parent, "text", **attrs).text = value


def path(parent, pts, stroke, width=1, *, fill="none", dash=None, close=False):
    if not pts:
        return
    geom = "M" + " L".join(f"{x:.2f},{y:.2f}" for x, y in pts) + (" Z" if close else "")
    node(parent, "path", d=geom, stroke=stroke, stroke_width=width, fill=fill,
         stroke_linecap="round", stroke_linejoin="round", stroke_dasharray=dash)


def circle(parent, x, y, r, fill, outline="none", width=1):
    node(parent, "circle", cx=round(x, 2), cy=round(y, 2), r=r,
         fill=fill, stroke=outline, stroke_width=width)


def frame(parent, x, y, w, h, fill, outline="none", width=1):
    node(parent, "rect", x=round(x, 2), y=round(y, 2), width=round(w, 2),
         height=round(h, 2), fill=fill, stroke=outline, stroke_width=width)


def mark(parent, kind, x, y, r=4.3):
    if kind == "pole":
        circle(parent, x, y, r, PAPER, PRIMARY, 1.9)
    elif kind == "secondary support":
        path(parent, [(x, y-r), (x+r, y+r), (x-r, y+r)], SECONDARY, 1.4,
             fill=PAPER, close=True)
    elif kind == "transformer":
        path(parent, [(x-r, y), (x, y-r), (x+r, y), (x, y+r)], "#452c1c",
             1.5, fill="#eaad5e", close=True)
    else:
        frame(parent, x-r, y-r, 2*r, 2*r, PAPER, DROP, 1.7)


def coords(f):
    return f["geometry"]["coordinates"]


def props(f):
    return f["properties"]


def feature_paths(f):
    typ, value = f["geometry"]["type"], coords(f)
    if typ == "Point":
        return [[value]]
    if typ == "LineString":
        return [value]
    if typ in ("MultiLineString", "Polygon"):
        return value
    raise ValueError(f"Unsupported geometry {typ}")


def geometry_bbox(f):
    pts = [p for line in feature_paths(f) for p in line]
    return min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)


def overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def approx_text_width(value, size):
    # Times New Roman advance widths, approximated for placement clearance only.
    return size * sum(.30 if c in " .,ilI1" else .79 if c in "MW" else
                      .52 if c.isdigit() else .59 for c in value)


def short_id(cid):
    return cid.removeprefix("SYN-")


def secondary_label(transformer):
    return f"{transformer['secondary_voltage_ln_v']:g}/{transformer['secondary_voltage_ll_v']:g} V"


def conductor_label(segment):
    sets = int(segment['parallel_sets'])
    prefix = f'{sets} × ' if sets > 1 else ''
    return f"{prefix}{segment['gauge']} {segment['material']}"


def conductor_title(segment):
    return (f"{segment['id']} · {conductor_label(segment)} · "
            f"{segment['electrical_length_m']:.1f} m one-way · "
            f"{segment['peak_loading_pct']:.1f}% of ampacity")


def meter_title(meter):
    return (f"{meter['meter_id']} · design import drop {meter['import_drop_pct']:.2f}% · "
            f"allocated conductor loss {meter['import_allocated_loss_kw']:.3f} kW · "
            f"export-case rise {meter['export_rise_pct']:.2f}%")


def read_sources():
    with (HERE/"F2 service connections.csv").open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    site = json.loads((HERE.parent/"Maps"/"Draft 03"/"Synthoria Draft 03.geojson").read_text())
    network = json.loads((HERE/"F2 distribution network.geojson").read_text())
    base = site["features"]
    features = network["features"]
    lookup = {props(f)["id"]: f for f in [*base, *features] if "id" in props(f)}
    homes = {props(f)["home_id"]: props(f) for f in base if props(f)["layer"] == "home"}
    ids = [r["customer_id"] for r in rows]
    expected = set(homes) | {"SYN-GAS01", "SYN-EV01"}
    if len(ids) != len(expected) or set(ids) != expected:
        raise ValueError("Service register must describe each of the 58 F2 customers exactly once")
    for r in rows:
        for column, layer in (("transformer_id","distribution_transformer"),
                              ("service_drop_id","service_drop"), ("service_point_id","service_point")):
            if props(lookup[r[column]])["layer"] != layer:
                raise ValueError(f"{r['customer_id']}: invalid {column}")
    return base, features, lookup, homes, rows


class View:
    def __init__(self, points, box, rotated=False):
        self.box = box
        self.rotated = rotated
        lon = [p[0] for p in points]
        lat = [p[1] for p in points]
        self.lon = (min(lon)+max(lon))/2
        self.lat = (min(lat)+max(lat))/2
        scaled = [self.relative(p) for p in points]
        rx = max(x for x, _ in scaled)-min(x for x, _ in scaled)
        ry = max(y for _, y in scaled)-min(y for _, y in scaled)
        x, y, w, h = box
        self.scale = min((w-84)/max(rx, 1), (h-48)/max(ry, 1))
        self.cx, self.cy = x+w/2, y+h/2
        half_lon = (h if rotated else w)/(2*MX*self.scale)
        half_lat = (w if rotated else h)/(2*MY*self.scale)
        self.geo_box = (self.lon-half_lon,self.lat-half_lat,self.lon+half_lon,self.lat+half_lat)

    def relative(self, p):
        east, north = (p[0]-self.lon)*MX, (p[1]-self.lat)*MY
        return (north, east) if self.rotated else (east, -north)

    def point(self, p):
        x, y = self.relative(p)
        return (self.cx+x*self.scale,self.cy+y*self.scale)

    def trace(self, parent, f, stroke, width, *, fill="none", dash=None):
        for line in feature_paths(f):
            path(parent, [self.point(p) for p in line], stroke, width, fill=fill,
                 dash=dash, close=f["geometry"]["type"]=="Polygon")


def cartography(parent, view, x, y):
    # Draw the north arrow and a measured scale outside the mapped features.
    if view.rotated:
        pts = [(x, y), (x+20,y)]
        head = [(x+14,y-3.5),(x+20,y),(x+14,y+3.5)]
    else:
        pts = [(x+9,y+6),(x+9,y-10)]
        head = [(x+5,y-4),(x+9,y-10),(x+13,y-4)]
    path(parent, pts, INK, 1.7)
    path(parent, head, INK, 1.7)
    label(parent,x+28,y+5,"N",15,weight="bold")
    length_m = next((length for length in (50, 25, 20, 10, 5) if length*view.scale<=97),5)
    left,right=x+54,x+54+length_m*view.scale
    path(parent,[(left,y-3),(left,y+2),(right,y+2),(right,y-3)],MUTED,1.5)
    label(parent,right+6,y+6,f"{length_m} m",14,fill=MUTED)


def draw_legend(root):
    x, y = 43, 114
    for name, color, dash in (("Primary span",PRIMARY,None),("Secondary span",SECONDARY,None),
                              ("Overhead drop",DROP,None),("Underground drop",DROP,"5 4")):
        path(root,[(x,y),(x+31,y)],color,3 if color==PRIMARY else 2.3,dash=dash)
        label(root,x+40,y+6,name,20)
        x += approx_text_width(name,20)+73
    for name, kind in (("Pole","pole"),("Secondary support","secondary support"),
                       ("Transformer","transformer"),("Meter point","customer")):
        mark(root,kind,x+5,y,6.4 if kind=="transformer" else 4.7)
        label(root,x+20,y+6,name,20)
        x += approx_text_width(name,20)+46


def panel(root, defs, number, spec, rows, lookup, base, network, tx_codes):
    street, title, subtitle = spec
    bx = 40 + (number % 2)*870
    by = 158 + (number//2)*(CARD_H+16)
    group = node(root,"g",id="panel-"+(street or "highway"))
    node(group,"title").text = f"{title}, {subtitle}"
    frame(group,bx,by,CARD_W,CARD_H,PAPER,"#acbfb5",1.1)
    label(group,bx+18,by+33,title,29,weight="bold")
    service_types = {secondary_label(props(lookup[r['transformer_id']])) for r in rows}
    if len(service_types) == 1:
        phases = {props(lookup[r['transformer_id']])['secondary_phases'] for r in rows}
        phase_note = {1: "single-phase", 3: "three-phase"}[phases.pop()] if len(phases) == 1 else ""
        subtitle = f"{subtitle} · {service_types.pop()} {phase_note}".rstrip()
    label(group,bx+20,by+55,subtitle,18,fill=MUTED)
    counts = f"{len(rows)} "+("homes" if street else "commercial meters")
    label(group,bx+CARD_W-18,by+29,counts,18,fill=MUTED,anchor="end")

    tx_groups = defaultdict(list)
    for r in rows:
        tx_groups[r["transformer_id"]].append(r["customer_id"])
    txs = sorted(tx_groups, key=tx_codes.get)
    footer_lines = (len(txs)+1)//2
    footer_y = by+CARD_H-(21*footer_lines+44)
    box=(bx+1,by+67,CARD_W-2,footer_y-(by+67)-10)
    x,y,w,h=box
    visible_parcels = {r["parcel_id"] if street else r["customer_id"] for r in rows}
    building_ids = {r["building_id"] for r in rows if r["building_id"]}
    drop_ids = {r["service_drop_id"] for r in rows}
    extent_ids = (building_ids if street else visible_parcels) | set(txs) | drop_ids
    pts=[p for identifier in sorted(extent_ids) for part in feature_paths(lookup[identifier]) for p in part]
    view=View(pts,box,rotated=street=="ST-SN")
    frame(group,x,y,w,h,"#f0f3eb")
    clipname="plot-"+(street or "highway")
    clip=node(defs,"clipPath",id=clipname)
    frame(clip,x,y,w,h,"white")
    plot=node(group,"g",clip_path=f"url(#{clipname})")

    for f in base:
        typ=props(f)["layer"]
        if typ not in ("public_road","residential_access","proposed_street","driveway_approach","public_river_shoreline"):
            continue
        if typ=="public_river_shoreline":
            if not street:
                view.trace(plot,f,"#88acb4",1.7)
            continue
        if typ=="driveway_approach":
            if props(f).get("parcel_id") in visible_parcels:
                view.trace(plot,f,"#a9aea3",.95)
        else:
            view.trace(plot,f,"#c3c8bc",8 if typ=="public_road" else 5.4)
            view.trace(plot,f,"#fdfcf5",5.8 if typ=="public_road" else 3.6)
    for identifier in sorted(visible_parcels):
        f=lookup[identifier]
        view.trace(plot,f,"#a7b5a5",1.05,fill="#e6ebe0")
    for identifier in sorted(building_ids):
        view.trace(plot,lookup[identifier],"#849e8f",1.15,fill=FILL)

    nearby=[f for f in network if overlap(geometry_bbox(f),view.geo_box)]
    for typ,color,width in (("primary_span",PRIMARY,4.0),("secondary_span",SECONDARY,2.0)):
        for f in nearby:
            if props(f)["layer"]==typ:
                line=node(plot,"g",data_asset_id=props(f)["id"])
                node(line,"title").text=conductor_title(props(f))
                view.trace(line,f,color,width)
    # Draw every registered service once. Underground laterals have a dashed stroke.
    for r in rows:
        f=lookup[r["service_drop_id"]]
        dash="5 3" if "underground" in str(props(f).get("installation","")).lower() else None
        service = node(plot,"g",id=r["service_drop_id"])
        node(service,"title").text=(f'{r["customer_id"]} · {meter_title(props(lookup[r["service_point_id"]]))} · '
                                    f'{conductor_title(props(f))}')
        view.trace(service,f,DROP,2.15,dash=dash)
    for f in nearby:
        typ=props(f)["layer"]
        if typ in ("distribution_pole","service_pole"):
            mark(plot,"pole" if typ=="distribution_pole" else "secondary support",*view.point(coords(f)),3.7)

    meters={r["customer_id"]:view.point(coords(lookup[r["service_point_id"]])) for r in rows}
    mounts={t:view.point(coords(lookup[t])) for t in txs}
    for p in meters.values():
        mark(plot,"customer",*p,3.5)
    for t in txs:
        assembly = node(plot,"g",id=t+"-panel-"+str(number+1))
        parameters=props(lookup[t])
        node(assembly,"title").text=(f"{t} · {parameters['nameplate_kva']:g} kVA · "
                                    f"{secondary_label(parameters)} · "+", ".join(sorted(tx_groups[t])))
        mark(assembly,"transformer",*mounts[t],7.0)

    taken=[(px-r,py-r,px+r,py+r) for collection,r in ((meters,5.1),(mounts,7.7)) for px,py in collection.values()]
    def place(pt,value,preferred,*,tx=False):
        px,py = pt
        size=16.5 if tx else 17.5
        text_w=approx_text_width(value,size)+3
        slots=[]
        # Customer labels start on the outward side of each service point.
        dx,dy=preferred
        if abs(dx)>abs(dy):
            slots += [(math.copysign(text_w/2+9,dx),0),(0,-16),(0,19)]
        else:
            slots += [(0,math.copysign(16,dy or -1)),(-text_w/2-9,0),(text_w/2+9,0)]
        slots += [(0,-18),(0,19),(-text_w/2-9,-12),(text_w/2+9,-12),
                  (-text_w/2-9,13),(text_w/2+9,13),(0,-31),(0,34),(-text_w-10,0),(text_w+10,0)]
        for ox,oy in slots:
            cx,cy=px+ox,py+oy
            bounds=(cx-text_w/2-1,cy-9,cx+text_w/2+1,cy+9)
            if (bounds[0]>=x+2 and bounds[1]>=y+1 and bounds[2]<=x+w-2 and
                bounds[3]<=y+h-1 and all(not overlap(bounds,b) for b in taken)):
                break
        else:
            raise ValueError(f"No clear label position for {value} in {title}, {subtitle}")
        taken.append(bounds)
        if math.hypot(ox,oy)>26:
            path(plot,[(px,py),(px+ox*.65,py+oy*.65)],"#7f8f84",.85)
        label(plot,cx,cy+5.6,value,size,weight="bold",fill="#724024" if tx else INK,anchor="middle",halo=True)
    row_mid_y=sum(py for _,py in mounts.values())/len(mounts)
    for t in txs:
        place(mounts[t],tx_codes[t],(0,-1),tx=True)
    for r in sorted(rows,key=lambda rec:rec["customer_id"]):
        cid=r["customer_id"];pt=meters[cid]
        if street:
            direction=(0,pt[1]-row_mid_y)
        else:
            direction=(1,0)
        place(pt,short_id(cid),direction)

    cartography(group,view,bx+CARD_W-212,by+50)
    path(group,[(bx+17,footer_y-5),(bx+CARD_W-17,footer_y-5)],"#cbd4c7",1)
    for i,t in enumerate(txs):
        xx=bx+18+(i % 2)*(CARD_W/2-3);yy=footer_y+13+(i//2)*21
        mark(group,"transformer",xx+4,yy-5,4.3)
        customers="  ".join(sorted(short_id(cid) for cid in tx_groups[t]))
        title_key=f"{tx_codes[t]}  {t}"
        parameters=props(lookup[t])
        label(group,xx+15,yy,title_key,14.5,weight="bold",fill="#6f4124")
        label(group,xx+212,yy,f"{parameters['nameplate_kva']:g} kVA",16,weight="bold",anchor="end")
        if street:
            label(group,xx+226,yy,customers,16)
        else:
            label(group,xx+226,yy,f"{customers} · {secondary_label(parameters)}",16)
    terminals=[props(lookup[r["service_point_id"]]) for r in rows]
    worst=max(terminals,key=lambda m:m["import_drop_pct"])
    rise=max(m["export_rise_pct"] for m in terminals)
    loss=sum(m["import_allocated_loss_kw"] for m in terminals)
    y=by+CARD_H-15
    path(group,[(bx+17,y-21),(bx+CARD_W-17,y-21)],"#d4dbd1",.8)
    label(group,bx+19,y,f"Import · largest drop {worst['import_drop_pct']:.2f}% at {short_id(worst['customer_id'])}"
          f"   ·   Allocated line loss {loss:.2f} kW",16,weight="bold")
    label(group,bx+CARD_W-18,y,f"Export · highest rise {rise:.2f}%",16,anchor="end",fill=MUTED)


def render():
    base,network,lookup,homes,rows=read_sources()
    tx_codes={t:f"T{i:02d}" for i,t in enumerate(sorted({r["transformer_id"] for r in rows}),1)}
    document=ET.Element(f"{{{NS}}}svg",{
        "width":str(WIDTH),"height":str(HEIGHT),"viewBox":f"0 0 {WIDTH} {HEIGHT}",
        "font-family":"Times New Roman, Times, serif","role":"img","aria-labelledby":"title description"})
    node(document,"title",id="title").text="West Hydro F2 customer service atlas"
    node(document,"desc",id="description").text=(
        "Six maps show primary spans, poles, transformers, secondary spans and service drops to "
        "each of 56 homes and two commercial meters. Transformer keys list customers, nameplate kVA and service voltages. "
        "Alderbank is oriented with north to the right. The other five maps are north up.")
    defs=node(document,"defs")
    frame(document,0,0,WIDTH,HEIGHT,"#f8f8ef")
    frame(document,40,27,5,49,"#44745d")
    label(document,59,58,"West Hydro",36,weight="bold")
    label(document,59,84,"Synthoria Township",19,fill=MUTED)
    label(document,WIDTH-40,64,"F2 customer service atlas",46,weight="bold",anchor="end")
    path(document,[(40,96),(WIDTH-40,96)],"#9caf9f",1)
    draw_legend(document)
    label(document,42,145,
          "Customer labels omit the SYN- prefix. Ratings apply to each complete transformer or bank. Service voltages are line-to-neutral / line-to-line.",
          17,fill=MUTED)
    for i,spec in enumerate(PANELS):
        street=spec[0]
        group=[r for r in rows if (homes[r["customer_id"]]["street_id"] if r["customer_id"] in homes else None)==street]
        panel(document,defs,i,spec,group,lookup,base,network,tx_codes)
    path(document,[(40,HEIGHT-48),(WIDTH-40,HEIGHT-48)],"#a4b5a8",1)
    label(document,42,HEIGHT-22,"Design cases · feeder takeoff to meter · conductor losses only",18,fill=MUTED)
    label(document,WIDTH-40,HEIGHT-22,"Public road and river context © OpenStreetMap contributors (ODbL)",17,fill=MUTED,anchor="end")
    return ET.ElementTree(document)


def rasterize(svg, png):
    if binary:=shutil.which("rsvg-convert"):
        subprocess.run([binary,"--width","3000","--output",str(png),str(svg)],check=True)
    elif binary:=shutil.which("node"):
        expr=("const sharp=require('sharp');"
              "sharp(process.argv[1],{density:140}).resize({width:3000}).png().toFile(process.argv[2])"
              ".catch(e=>{console.error(e);process.exitCode=1;});")
        subprocess.run([binary,"-e",expr,str(svg),str(png)],cwd=HERE,check=True)
    else:
        raise SystemExit("Install rsvg-convert or Node.js with sharp to export a PNG.")


def export_pdf(svg, destination, soffice, font_dir):
    if not soffice:
        raise SystemExit("Install LibreOffice Draw or pass --soffice /path/to/soffice.")
    if not font_dir or not font_dir.is_dir():
        raise SystemExit("Pass --font-dir pointing to the Times New Roman regular and bold fonts.")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        atlas = ET.parse(svg)
        atlas.getroot().set("font-family", "Times New Roman")
        for text in atlas.iter(f"{{{NS}}}text"):
            text.set("font-family", "Times New Roman")
        # Draw imports a stroked SVG text label as an outline. Restore the
        # searchable, coloured glyphs above the halo in the PDF-specific copy.
        for parent in atlas.iter():
            for i, child in reversed(list(enumerate(parent))):
                if child.tag == f"{{{NS}}}text" and "stroke" in child.attrib:
                    foreground = deepcopy(child)
                    for attr in ("paint-order", "stroke", "stroke-width", "stroke-linejoin"):
                        foreground.attrib.pop(attr, None)
                    parent.insert(i+1, foreground)
        source = work / svg.name
        atlas.write(source, encoding="utf-8", xml_declaration=True)
        config = ET.Element("fontconfig")
        ET.SubElement(config, "dir").text = str(font_dir.resolve())
        ET.SubElement(config, "cachedir").text = str(work/"font-cache")
        fc = work/"fonts.conf"
        ET.ElementTree(config).write(fc, encoding="utf-8", xml_declaration=True)
        subprocess.run([
            str(soffice), "-env:UserInstallation="+(work/"profile").as_uri(),
            "--headless", "--convert-to", "pdf:draw_pdf_Export", "--outdir", str(work), str(source)
        ], check=True, env={**os.environ, "FONTCONFIG_FILE": str(fc)})
        output = source.with_suffix(".pdf")
        if not output.is_file():
            raise SystemExit("LibreOffice did not produce the PDF.")
        shutil.copyfile(output, destination)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--svg-only",action="store_true")
    parser.add_argument("--pdf", action="store_true", help="also export a searchable vector PDF")
    parser.add_argument("--font-dir", type=Path, default=Path("/System/Library/Fonts/Supplemental"),
                        help="directory containing Times New Roman regular and bold fonts")
    parser.add_argument("--soffice", default=shutil.which("soffice") or shutil.which("libreoffice"),
                        help="LibreOffice Draw executable")
    args=parser.parse_args()
    svg=HERE/"F2 customer service atlas.svg"
    render().write(svg,encoding="utf-8",xml_declaration=True)
    if not args.svg_only:
        rasterize(svg,svg.with_suffix(".png"))
    if args.pdf:
        export_pdf(svg,svg.with_suffix(".pdf"),args.soffice,args.font_dir)
