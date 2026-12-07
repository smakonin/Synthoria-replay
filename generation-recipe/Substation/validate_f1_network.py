"""Independently check the released Faux Mill service geometry and its meter boundary.

Run from any working directory with Python 3.10+. Input files are read-only.
The complete mill profile is identified by the hash in its independent, all-minute
validation report. Customer energy is checked against the same file's columns.
"""
import csv
import gzip
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

from validate_service_ratings import check_service_voltages
from validate_conductor_results import check_conductor_results
from xml.etree import ElementTree

from validate_f2_network import (STATION, boundary_distance, check, coords, inside,
                                 intersection, props, rows, unique, validate_takeoff, xy)

SUB = Path(__file__).resolve().parent
ROOT = SUB.parent
SOURCE = 'SUB01-F1-OUT'
MILL = 'SYN-MILL01'
METER = 'SYN-M-MILL01'
PUMP = 'MILL-PUMP01'
INTAKE = 'MILL-RIV-IN01'
WATER_METER = 'SYN-WM-MILL01'
MILL_SITE = 'F1-LOAD-PLANT01'
PUMP_LOAD = 'F1-LOAD-PUMP01'
SWITCH = 'F1-SW-MILL01'
CONTROL = 'F1-CTRL-PUMP01'
TRANSFORMER = 'F1-TX-MILL01'
SERVICE = 'F1-SP-MILL01'


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def crop_geometry(geom):
    """Yield individual lines or polygon boundaries for obstruction checks."""
    kind = geom['type']
    if kind == 'LineString':
        return [geom['coordinates']]
    if kind in {'MultiLineString', 'Polygon'}:
        return geom['coordinates']
    return []


def valid_point(pt):
    return (len(pt) == 2 and all(isinstance(v, (int, float)) and math.isfinite(v) for v in pt)
            and -180 <= pt[0] <= 180 and -90 <= pt[1] <= 90)


def path(node, edges, incoming):
    result = []
    seen = set()
    while node != SOURCE:
        check(node not in seen and node in incoming, f'Disconnected or cyclic path at {node}')
        seen.add(node)
        edge = incoming[node]
        result.append(edge)
        node = props(edges[edge])['from_node_id']
    return list(reversed(result))


def check_geometry(base, network):
    source = validate_takeoff(base, network, 'F1', SOURCE)
    check(network['customer_id'] == MILL and network['billing_meter_id'] == METER,
          'Incorrect mill or meter ID in network header')
    net = unique(((props(f)['id'], f) for f in network['features']), 'F1 asset ID')
    counts = Counter(props(f)['layer'] for f in net.values())
    check(counts == network['asset_counts'], 'Incorrect asset inventory in network header')
    layers = set(counts)
    embedded = {key: f for key, f in base.items()
                if props(f).get('feeder_id') == 'F1' and props(f)['layer'] in layers}
    check(embedded == net, 'Embedded F1 distribution assets differ from standalone release')
    nodes = {SOURCE: source}
    lines = {}
    for aid, feat in net.items():
        p = props(feat)
        check(p['feeder_id'] == 'F1', f'{aid}: wrong feeder')
        if feat['geometry']['type'] == 'Point':
            nodes[aid] = coords(feat)
            check(valid_point(nodes[aid]), f'{aid}: invalid WGS84 point')
            if p['layer'] == 'distribution_pole':
                check(0 < p['attachment_height_agl_m'] <= p['height_agl_m'],
                      f'{aid}: invalid pole attachment')
        else:
            geom = coords(feat)
            check(feat['geometry']['type'] == 'LineString' and len(geom) >= 2 and
                  all(valid_point(q) for q in geom), f'{aid}: invalid WGS84 line')
            length = sum(math.dist(xy(a),xy(b)) for a,b in zip(geom,geom[1:]))
            check(length > 0 and abs(p['length_m'] - length) < .025, f'{aid}: invalid plan length')
            lines[aid] = feat
        for key, val in p.items():
            if 'height' in key and 'agl' in key:
                check(isinstance(val, (int, float)) and math.isfinite(val) and val >= 0,
                      f'{aid}: invalid ground-relative height')
    incoming = {}
    for aid, line in lines.items():
        p = props(line)
        a, b = p['from_node_id'], p['to_node_id']
        check(a in nodes and b in nodes and a != b and b not in incoming and b != SOURCE,
              f'{aid}: absent, cyclic or multiply-fed endpoint')
        incoming[b] = aid
        geom = coords(line)
        check(geom[0] == nodes[a] and geom[-1] == nodes[b], f'{aid}: line endpoint differs from node')
        for key in ('from_attachment_height_agl_m','to_attachment_height_agl_m'):
            check(key in p, f'{aid}: missing {key}')
        if p['installation'] == 'underground':
            check(p['burial_depth_m'] > 0 and p['z_profile'], f'{aid}: missing underground profile')
            for endpoint, key in [(a,'from_attachment_height_agl_m'),(b,'to_attachment_height_agl_m')]:
                equip = props(net[endpoint])
                field = 'attachment_height_agl_m'
                if equip['layer'] == 'distribution_transformer':
                    field = 'primary_attachment_agl_m' if endpoint == b else 'secondary_attachment_agl_m'
                check(p[key] == equip[field], f'{aid}: wrong endpoint height at {endpoint}')
        else:
            check(p['installation'] == 'overhead' and p['layer'] == 'primary_span', f'{aid}: unknown conductor')
            for endpoint, key in [(a,'from_attachment_height_agl_m'),(b,'to_attachment_height_agl_m')]:
                if endpoint == SOURCE:
                    continue
                pole = props(net[endpoint])
                check(pole['layer'] == 'distribution_pole' and p[key] == pole['attachment_height_agl_m'],
                      f'{aid}: span does not meet the pole at its recorded attachment height')
    check(set(incoming) == set(nodes)-{SOURCE}, 'Some electrical nodes have no incoming edge')
    paths = {node: path(node, lines, incoming) for node in nodes}
    check({aid for q in paths.values() for aid in q} == set(lines), 'Orphan line asset')
    check(sum(props(f)['from_node_id'] == SOURCE for f in lines.values()) == 1,
          'F1 must have one feeder head')
    return net, nodes, lines, paths


def check_siting(base, net, nodes, lines):
    # The route is on the south bank of Cedar River. The pipe from the intake
    # is a distinct water asset. The electrical route ends at the pump on land.
    barrier_layers = {'railway','public_river_shoreline','public_road','freight_access'}
    for asset, f in base.items():
        if props(f)['layer'] not in barrier_layers:
            continue
        barrier = crop_geometry(f['geometry'])
        for wire, line in lines.items():
            pts=coords(line)
            hits = [pt for a,b in zip(pts,pts[1:]) for ring in barrier for c,d in zip(ring,ring[1:])
                    if (pt := intersection(a,b,c,d)) is not None]
            check(not hits, f'{wire}: unexpected crossing of {asset}')
    mill = coords(base[MILL])[0]
    for asset in (TRANSFORMER, SERVICE, SWITCH, CONTROL, PUMP_LOAD, MILL_SITE):
        check(inside(nodes[asset], mill), f'{asset}: outside the mill site')
    for asset,f in base.items():
        if props(f)['layer'] not in {'freight_yard','facility_parking'}:
            continue
        ring = coords(f)[0]
        for node, pt in nodes.items():
            check(not inside(pt,ring) and boundary_distance(pt,ring) > .01,
                  f'{node}: falls in a parking or freight operating area ({asset})')
    check(nodes[PUMP_LOAD] == coords(base[PUMP]) and nodes[PUMP_LOAD] != coords(base[INTAKE]),
          'Pump electrical terminus does not match the mapped pump')
    conduit = coords(base['MILL-RIV-CON01'])
    pump, intake = props(base[PUMP]), props(base[INTAKE])
    check(pump['electric_meter_id'] == intake['pump_electric_meter_id'] == METER and
          pump['electric_load_id'] == intake['pump_electric_load_id'] == props(base[MILL])['pump_electric_load_id'] == PUMP_LOAD and
          intake['pump_id'] == PUMP and pump['electric_service_point_id'] == SERVICE and
          pump['electric_controller_id'] == CONTROL, 'Mill and water assets do not join the electrical network')
    motor = props(lines[pump['electric_circuit_id']])
    check(motor['from_node_id'] == CONTROL and motor['to_node_id'] == PUMP_LOAD,
          'Water pump does not reference its electric motor circuit')
    check(conduit[0] == coords(base[INTAKE]) and conduit[-1] == nodes[PUMP_LOAD],
          'Water intake and pump link endpoints do not match')
    check(props(base['MILL-RIV-CON01'])['origin_id'] == INTAKE and
          props(base['MILL-RIV-CON01'])['destination_id'] == PUMP, 'Hydraulic link ID mismatch')


def check_profile():
    mill = ROOT / 'Sawmill'
    profile = mill / 'Generated' / 'faux-mill-minute-2015-2017.csv.gz'
    report = read_json(mill / 'Validation' / 'independent-validation.json')
    manifest = read_json(mill / 'Generated' / 'manifest.json')
    check(report['passed'] and all(report['checks'].values()) and not report['violations'],
          'Existing all-minute sawmill validation did not pass')
    boundary = {key: report['boundary'][key] for key in
                ('customer','feeder','net_import_kw','pump_included_once')}
    check(boundary == dict(customer=MILL,feeder='F1',net_import_kw='total_kw',pump_included_once=True)
          and manifest['boundary'] == report['boundary'], 'Sawmill profile accounting boundary differs')
    digest = hashlib.sha256()
    with profile.open('rb') as src:
        for chunk in iter(lambda: src.read(1024*1024), b''):
            digest.update(chunk)
    check(digest.hexdigest() == manifest['outputs'][profile.name] ==
          report['files'][profile.relative_to(mill).as_posix()], 'Minute data changed since validation')
    with gzip.open(profile, 'rt', newline='') as src:
        columns = next(csv.reader(src))
    check('mill_meter_m3' in columns and 'river_pump_kw' in columns and 'total_kw' in columns,
          'Electricity or water columns missing')
    components = {c for c in columns if c.endswith('_kw') and c != 'total_kw'}
    check(len(components) == 8 and report['max_errors']['component_sum_kw'] < 1e-7,
          'Mill component set differs or does not reconcile to meter')
    return components, report['coverage']['rows']


def ids(text):
    return text.split('|') if text else []


def check_services(base, net, lines, paths, service_rows, load_rows, feeder_rows):
    check(len(service_rows) == 1 and len(load_rows) == 2, 'Expected one billing row and two internal loads')
    reg = unique(((r['customer_id'],r) for r in feeder_rows), 'billing customer')
    unique(((r['electric_meter_id'],r) for r in feeder_rows), 'billing meter')
    check(Counter(r['feeder_id'] for r in feeder_rows) == {'F1':1,'F2':58}, 'Wrong utility customer totals')
    r = service_rows[0]
    info = props(base[MILL])
    check(r['source_node_id'] == SOURCE and r['substation_id'] == reg[MILL]['substation_id'] == STATION and
          r['customer_id'] == r['facility_id'] == MILL and r['feeder_id'] == reg[MILL]['feeder_id'] == 'F1'
          and r['branch_id'] == info['service_branch_id'] == 'F1-MILL' and
          r['meter_id'] == reg[MILL]['electric_meter_id'] == info['electric_meter_id'] == METER,
          'Mill source, service branch, or billing meter differs between registers')
    check(props(base['F1'])['serves'] == [MILL] and props(base['F1-MILL'])['customer_id'] == MILL,
          'Base feeder guides do not serve Faux Mill')
    check(all(props(base[item])['water_meter_id'] == WATER_METER
              for item in [MILL, PUMP, INTAKE, 'MILL-RIV-CON01']) and WATER_METER != METER,
          'Mill electricity and withdrawal meters must be distinct')
    check(props(net[TRANSFORMER])['mounting'] == 'ground_pad' and not r['transformer_pole_id'] and
          props(net[r['riser_pole_id']])['support_role'] == 'terminal_riser' and
          props(lines[ids(r['primary_cable_ids'])[0]])['from_node_id'] == r['riser_pole_id'],
          'Invalid pole-to-underground transition or transformer mounting')
    check(r['service_point_id'] == info['service_point_id'] == SERVICE and
          r['transformer_id'] == info['transformer_id'] == TRANSFORMER and
          r['service_drop_id'] == info['service_drop_id'], 'Facility-to-asset links do not match')
    sp = props(net[SERVICE])
    check(sp['meter_id'] == METER and sp['customer_id'] == MILL and sp['billing_meter'] and
          sp['system_side'] == 'meter_boundary' and sp['profile_column'] == 'total_kw' and
          sp['profile_path'] == 'Sawmill/Generated/faux-mill-minute-2015-2017.csv.gz',
          'Meter does not read the mill profile at the utility boundary')
    check(sum(props(f)['layer']=='distribution_transformer' for f in net.values()) == 1 and
          sum(props(f)['layer']=='service_point' for f in net.values()) == 1,
          'F1 must have one transformer and one utility service point')
    upstream = paths[SERVICE]
    for kind,key in (('primary_span','primary_span_ids'),('primary_cable','primary_cable_ids'),
                     ('secondary_span','secondary_span_ids'),('service_drop','service_drop_id')):
        check([a for a in upstream if props(lines[a])['layer']==kind]==ids(r[key]),
              f'Mill meter path does not agree with {key}')
    primary = [props(lines[aid]) for aid in upstream if props(lines[aid])['layer'] in ('primary_span','primary_cable')]
    branches = list(dict.fromkeys(p['branch_id'] for p in primary))
    check(branches == ids(r['primary_route_ids']) == ['F1','F1-MILL'], 'Incorrect feeder guides in mill path')
    sending_nodes = [props(lines[i])['from_node_id'] for i in upstream]
    check(sending_nodes[0] == SOURCE and sending_nodes.count(TRANSFORMER) == 1 and
          sending_nodes[-1] == TRANSFORMER, 'Transformer must feed the billing meter')
    check({i for i in lines if props(lines[i])['layer'] != 'customer_circuit'} == set(upstream),
          'Unregistered upstream service')
    return upstream


def check_loads(net, lines, paths, upstream, load_rows, components):
    assigned = Counter()
    terminals = set()
    for r in load_rows:
        circuits = ids(r['customer_circuit_ids'])
        check(circuits and all(i in lines and props(lines[i])['layer']=='customer_circuit'
                               for i in circuits), 'Unknown internal mill circuit')
        terminal = props(lines[circuits[-1]])['to_node_id']
        check(terminal in {MILL_SITE, PUMP_LOAD} and terminal not in terminals,
              f'{terminal}: missing or repeated downstream load')
        terminals.add(terminal)
        check(paths[terminal] == upstream + circuits, f'{terminal}: registered path differs from the graph')
        lp = props(net[terminal])
        check(r['load_terminal_id'] == terminal and r['customer_id'] == lp['customer_id'] == MILL and
              r['feeder_id'] == 'F1' and r['meter_id'] == lp['meter_id'] == METER and
              r['service_point_id'] == lp['service_point_id'] == SERVICE and
              lp['system_side'] == 'mill_customer' and r['included_in_column'] == 'total_kw' and
              r['profile_path'] == lp['profile_path'] == props(net[SERVICE])['profile_path'],
              f'{terminal}: incorrect meter, series or downstream equipment linkage')
        if terminal == PUMP_LOAD:
            check(r['equipment_id'] == lp['equipment_id'] == PUMP and lp['water_intake_id'] == INTAKE and
                  r['water_meter_id'] == lp['water_meter_id'] == WATER_METER,
                  'Pump load does not resolve to pump and withdrawal meter')
        else:
            check(not r['water_meter_id'] and not r['equipment_id'], 'Non-pump branch assigned a water asset')
        physical = [props(lines[edge])['to_node_id'] for edge in circuits]
        required = [SWITCH, CONTROL, PUMP_LOAD] if terminal == PUMP_LOAD else [SWITCH, MILL_SITE]
        check(physical == required, f'{terminal}: incorrect downstream equipment order')
        columns = ids(r['profile_columns'])
        check(columns == lp['profile_columns'] and set(columns) == ({'river_pump_kw'} if terminal == PUMP_LOAD else components-{'river_pump_kw'}),
              f'{terminal}: incorrect end-use columns')
        assigned.update(columns)
    check(assigned == Counter(components), 'Component mapping double-counts or omits a load')
    traced = set(paths[MILL_SITE]) | set(paths[PUMP_LOAD])
    check(traced == set(lines), 'Disconnected or unregistered equipment beyond the meter')


def check_map_artwork(net):
    expected = set(net)
    township = ROOT/'Maps'/'Draft 03'/'Synthoria 2D Draft 03.svg'
    for artwork, viewports in ((township, ('overview', 'detailWEST')),
                               (SUB/'West Hydro service map.svg', ('electrical-siting',))):
        root = ElementTree.parse(artwork)
        for viewport in viewports:
            chart = root.find(f'.//*[@clip-path="url(#{viewport})"]')
            check(chart is not None, f'{artwork.name}: unknown viewport {viewport}')
            groups = chart.findall('.//*[@data-role="f1-distribution"]')
            check(len(groups)==1, f'{artwork.name}: expected one F1 overlay in {viewport}')
            ids_in_view = {elem.get('data-asset-id') for elem in groups[0].iter()
                           if elem.get('data-asset-id')}
            check(expected <= ids_in_view,
                  f'{artwork.name}/{viewport}: missing assets {sorted(expected - ids_in_view)}')


def main():
    town = read_json(ROOT/'Maps'/'Draft 03'/'Synthoria Draft 03.geojson')
    network = read_json(SUB/'F1 distribution network.geojson')
    base = unique(((props(f)['id'],f) for f in town['features'] if props(f).get('id')), 'township ID')
    check(town['type'] == network['type'] == 'FeatureCollection','Invalid GeoJSON collection')
    net, nodes, lines, paths = check_geometry(base, network)
    check_siting(base, net, nodes, lines)
    components, samples = check_profile()
    service_rows = rows(SUB/'F1 service connections.csv')
    load_rows = rows(SUB/'F1 mill load connections.csv')
    check_service_voltages(network, service_rows, 'F1', load_rows)
    check_conductor_results(network, service_rows, 'F1')
    upstream = check_services(base, net, lines, paths, service_rows, load_rows,
                              rows(SUB/'feeder-customers.csv'))
    check_loads(net, lines, paths, upstream, load_rows, components)
    check_map_artwork(net)
    result = dict(sorted(Counter(props(f)['layer'] for f in net.values()).items()))
    result.update(assets=len(net), billing_meters=len(service_rows), downstream_groups=len(load_rows),
                  additive_profile_components=len(components), validated_profile_minutes=samples)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
