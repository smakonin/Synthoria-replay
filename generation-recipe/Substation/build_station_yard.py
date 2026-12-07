"""Build the fictional single-bus West Hydro yard. Run with Python 3.10+.

The sizing record supplies adopted nominal voltages and the transformer nameplate.
Feeder builders use station_interfaces() for the three physical and electrical joins.
"""
import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from transformer_flow_metadata import apply_station_flow

HERE = Path(__file__).resolve().parent
TOWNSHIP = HERE.parent / 'Maps/Draft 03/Synthoria Draft 03.geojson'
STATION = 'SYN-SUB01'
EAST_M = 111_320 * math.cos(math.radians(49.438))
NORTH_M = 111_220
NET = HERE / 'West Hydro station network.geojson'
REGISTER = HERE / 'West Hydro station connections.csv'
SIZING = HERE / 'West Hydro transformer sizing.json'

# Positions in metres east and north of the station footprint centre. All
# electrical geometry is collective (a single line represents a whole circuit).
# Interface heights match the separate feeder and transmission line attachments.
PORTS = {
    'WH-TX01': ('SUB01-LINE-IN', 'SUB01-G-IN', -12, 20, 12., 'WH-TX01'),
    'F1': ('SUB01-F1-OUT', 'SUB01-G-F1', 4, -21, 10., 'F1-SPAN-001'),
    'F2': ('SUB01-F2-OUT', 'SUB01-G-F2', 17, 20, 10., 'F2-SPAN-MAIN-001'),
}


def coordinates(center, east, north):
    return [round(center[0] + east/EAST_M, 8), round(center[1] + north/NORTH_M, 8)]


def electrical_design():
    design = json.loads(SIZING.read_text())['electrical_design']
    primary = design['feeder_nominal_kv_ll']
    high = design['transmission_nominal_kv_ll']
    rating = design['transformer_nameplate_mva']
    if set(primary) != {'F1', 'F2'}:
        raise ValueError('The station design must specify F1 and F2')
    for value in (high, primary['F1'], primary['F2'], rating):
        if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
            raise ValueError('Station voltages and transformer nameplate must be finite positive numbers')
    if primary['F1'] != primary['F2'] or high <= primary['F1']:
        raise ValueError('Both feeders must share the low-side voltage of the station step-down transformer')
    return design


def station_interfaces(station_center, design=None):
    """Return the physical ownership joins at the line entrance and two feeder bays."""
    if design is None:
        design = electrical_design()
    voltages = {'WH-TX01': design['transmission_nominal_kv_ll'], **design['feeder_nominal_kv_ll']}
    return {key: {'id': terminal, 'equipment_id': equipment,
                  'coordinates': coordinates(station_center, east, north),
                  'attachment_height_agl_m': height, 'external_asset_id': external,
                  'nominal_kv_ll': voltages[key]}
            for key, (terminal, equipment, east, north, height, external) in PORTS.items()}


# identifier, role, label, centre east/north, width/depth, envelope top, body
# base/top, simplified 3D shape. The bus body is elevated above local ground.
EQUIPMENT = [
    ('SUB01-G-IN', 'incoming_gantry', 'Incoming line gantry', -12, 20, 7, 2, 12.8, 0, 12.8, 'two_post_gantry'),
    ('SUB01-CB-IN', 'incoming_breaker', 'Incoming line breaker', -14, 10, 3.8, 4.0, 5.4, 0, 3.2, 'breaker_assembly'),
    ('SUB01-T1', 'power_transformer', 'Station transformer T1', -13, -3, 8, 7, 5.9, 0, 3.8, 'transformer_tank'),
    ('SUB01-B1', 'distribution_bus', 'Distribution bus B1', 0, 0, 1.1, 20.5, 5.2, 4.9, 5.2, 'supported_rigid_bus'),
    ('SUB01-CB-F1', 'feeder_breaker', 'F1 mill feeder breaker', 5, -10, 3.4, 2.8, 4.5, 0, 2.8, 'breaker_assembly'),
    ('SUB01-CB-F2', 'feeder_breaker', 'F2 community feeder breaker', 8, 10, 3.4, 2.8, 4.5, 0, 2.8, 'breaker_assembly'),
    ('SUB01-G-F1', 'feeder_gantry', 'F1 mill feeder takeoff', 4, -21, 5, 1.8, 10.8, 0, 10.8, 'two_post_gantry'),
    ('SUB01-G-F2', 'feeder_gantry', 'F2 community feeder takeoff', 17, 20, 5, 1.8, 10.8, 0, 10.8, 'two_post_gantry'),
]

# Internal terminal coordinates are relative to the station centre. The
# transformer HV/LV and each breaker line/load side have distinct terminals.
INTERNAL_TERMINALS = [
    ('SUB01-CBI-LINE', 'SUB01-CB-IN', 'line_side', -14, 11.6, 5.1, 'transmission'),
    ('SUB01-CBI-LOAD', 'SUB01-CB-IN', 'load_side', -14, 8.4, 5.1, 'transmission'),
    ('SUB01-T1-HV', 'SUB01-T1', 'high_voltage', -13, 0, 5.6, 'transmission'),
    ('SUB01-T1-LV', 'SUB01-T1', 'low_voltage', -9.5, -3, 4.4, 'distribution'),
    ('SUB01-B1-IN', 'SUB01-B1', 'bus_infeed', 0, 0, 5.1, 'distribution'),
    ('SUB01-B1-F1', 'SUB01-B1', 'bus_tap', 0, -10, 5.1, 'distribution'),
    ('SUB01-B1-F2', 'SUB01-B1', 'bus_tap', 0, 10, 5.1, 'distribution'),
    ('SUB01-CB1-LINE', 'SUB01-CB-F1', 'line_side', 3.6, -10, 4.1, 'distribution'),
    ('SUB01-CB1-LOAD', 'SUB01-CB-F1', 'load_side', 6.4, -10, 4.1, 'distribution'),
    ('SUB01-CB2-LINE', 'SUB01-CB-F2', 'line_side', 6.6, 10, 4.1, 'distribution'),
    ('SUB01-CB2-LOAD', 'SUB01-CB-F2', 'load_side', 9.4, 10, 4.1, 'distribution'),
]

# Two bus sections share an infeed terminal. Internal electrical paths represent
# device connectivity and are not additional external wires in a rendered twin.
CONNECTIONS = [
    ('SUB01-J-IN', 'overhead_jumper', 'SUB01-LINE-IN', 'SUB01-CBI-LINE', ''),
    ('SUB01-PATH-CBI', 'breaker_path', 'SUB01-CBI-LINE', 'SUB01-CBI-LOAD', 'SUB01-CB-IN'),
    ('SUB01-J-HV', 'overhead_jumper', 'SUB01-CBI-LOAD', 'SUB01-T1-HV', ''),
    ('SUB01-PATH-T1', 'transformer_path', 'SUB01-T1-HV', 'SUB01-T1-LV', 'SUB01-T1'),
    ('SUB01-J-LV', 'overhead_jumper', 'SUB01-T1-LV', 'SUB01-B1-IN', ''),
    ('SUB01-BAR-F1', 'bus_section', 'SUB01-B1-IN', 'SUB01-B1-F1', 'SUB01-B1'),
    ('SUB01-J-CB1', 'overhead_jumper', 'SUB01-B1-F1', 'SUB01-CB1-LINE', ''),
    ('SUB01-PATH-CB1', 'breaker_path', 'SUB01-CB1-LINE', 'SUB01-CB1-LOAD', 'SUB01-CB-F1'),
    ('SUB01-J-F1', 'overhead_jumper', 'SUB01-CB1-LOAD', 'SUB01-F1-OUT', ''),
    ('SUB01-BAR-F2', 'bus_section', 'SUB01-B1-IN', 'SUB01-B1-F2', 'SUB01-B1'),
    ('SUB01-J-CB2', 'overhead_jumper', 'SUB01-B1-F2', 'SUB01-CB2-LINE', ''),
    ('SUB01-PATH-CB2', 'breaker_path', 'SUB01-CB2-LINE', 'SUB01-CB2-LOAD', 'SUB01-CB-F2'),
    ('SUB01-J-F2', 'overhead_jumper', 'SUB01-CB2-LOAD', 'SUB01-F2-OUT', ''),
]
BRANCH_EQUIPMENT = {'SUB01-CB-F1':'F1', 'SUB01-G-F1':'F1', 'SUB01-CB-F2':'F2', 'SUB01-G-F2':'F2'}


def feature(layer, identity, geometry_type, coords, **attributes):
    return {'type':'Feature', 'properties':{'layer':layer, 'id':identity, 'station_id':STATION,
                                            'geometry_basis':'Synthetic design', **attributes},
            'geometry':{'type':geometry_type, 'coordinates':coords}}


def equipment_features(center):
    result = []
    for ident, kind, label, east, north, width, depth, top, low_body, high_body, shape in EQUIPMENT:
        ring = [coordinates(center, east+dx*width/2, north+dy*depth/2)
                for dx, dy in [(-1,-1), (1,-1), (1,1), (-1,1), (-1,-1)]]
        attrs = dict(equipment_type=kind, label=label, center_coordinates=coordinates(center,east,north),
                     footprint_east_west_m=width, footprint_north_south_m=depth,
                     height_agl_m=top, body_base_height_agl_m=low_body, body_top_height_agl_m=high_body,
                     render_shape=shape)
        if ident in BRANCH_EQUIPMENT:
            attrs['feeder_id'] = BRANCH_EQUIPMENT[ident]
        if kind.endswith('breaker'):
            attrs['default_state'] = 'closed'
        result.append(feature('station_equipment', ident, 'Polygon', [ring], **attrs))
    return result


def build(station):
    center = station['properties']['station_center']
    design = electrical_design()
    ports = station_interfaces(center, design)
    voltages = {'transmission': ports['WH-TX01']['nominal_kv_ll'],
                'distribution': ports['F1']['nominal_kv_ll']}
    equipment = equipment_features(center)
    terminals = {}
    for ident, owner, role, east, north, height, domain in INTERNAL_TERMINALS:
        terminals[ident] = feature('station_terminal', ident, 'Point', coordinates(center,east,north),
                                   equipment_id=owner, terminal_role=role, attachment_height_agl_m=height,
                                   voltage_domain=domain, nominal_kv_ll=voltages[domain])
    for key, port in ports.items():
        incoming = key == 'WH-TX01'
        ident = port['id']
        terminals[ident] = feature('station_terminal', ident, 'Point', port['coordinates'],
                                   equipment_id=port['equipment_id'],
                                   terminal_role='line_receiving' if incoming else 'feeder_takeoff',
                                   attachment_height_agl_m=port['attachment_height_agl_m'],
                                   voltage_domain='transmission' if incoming else 'distribution',
                                   nominal_kv_ll=port['nominal_kv_ll'],
                                   external_asset_id=port['external_asset_id'])
    for unit in equipment:
        p = unit['properties']
        p['terminal_ids'] = [ident for ident, t in terminals.items() if t['properties']['equipment_id']==p['id']]
        if p['equipment_type'] == 'power_transformer':
            p.update(high_side_nominal_kv_ll=voltages['transmission'],
                     low_side_nominal_kv_ll=voltages['distribution'],
                     nameplate_mva=design['transformer_nameplate_mva'])
        else:
            p['nominal_kv_ll'] = terminals[p['terminal_ids'][0]]['properties']['nominal_kv_ll']
        if 'feeder_id' in p:
            for ident in p['terminal_ids']:
                terminals[ident]['properties']['feeder_id'] = p['feeder_id']
    for key in ('F1','F2'):
        terminals[f'SUB01-B1-{key}']['properties']['feeder_id'] = key

    lines = []
    rows = []
    for ident, kind, start, end, owner in CONNECTIONS:
        a, b = terminals[start], terminals[end]
        entry, exit_ = a['properties'], b['properties']
        coords = [a['geometry']['coordinates'], b['geometry']['coordinates']]
        length = math.hypot((coords[1][0]-coords[0][0])*EAST_M,(coords[1][1]-coords[0][1])*NORTH_M)
        edge = dict(connection_type=kind, from_node_id=start, to_node_id=end,
                    from_nominal_kv_ll=entry['nominal_kv_ll'], to_nominal_kv_ll=exit_['nominal_kv_ll'],
                    from_attachment_height_agl_m=entry['attachment_height_agl_m'],
                    to_attachment_height_agl_m=exit_['attachment_height_agl_m'],
                    length_m=round(length,3),
                    render_role={'overhead_jumper':'conductor', 'bus_section':'rigid_bus',
                                 'breaker_path':'internal_device_link', 'transformer_path':'internal_device_link'}[kind])
        if owner:
            edge['equipment_id'] = owner
        if kind=='breaker_path':
            edge['default_state'] = 'closed'
        if 'feeder_id' in exit_:
            edge['feeder_id'] = exit_['feeder_id']
        lines.append(feature('station_connection',ident,'LineString',coords,**edge))
        rows.append(dict(connection_id=ident, station_id=STATION, connection_type=kind,
                         from_node_id=start, from_equipment_id=entry['equipment_id'],
                         to_node_id=end, to_equipment_id=exit_['equipment_id'],
                         feeder_id=edge.get('feeder_id',''), device_id=owner,
                         default_state=edge.get('default_state',''),
                         from_external_asset_id=entry.get('external_asset_id',''),
                         to_external_asset_id=exit_.get('external_asset_id',''),
                         from_nominal_kv_ll=entry['nominal_kv_ll'], to_nominal_kv_ll=exit_['nominal_kv_ll']))
    features = [*equipment, *terminals.values(), *lines]
    network = {'type':'FeatureCollection', 'name':'West Hydro substation yard',
               'station_id':STATION, 'station_center':center, 'interfaces':ports,
               'electrical_design':design, 'sizing_record':SIZING.name,
               'description':'One station transformer and one unsectionalized distribution bus. Terminal IDs define electrical joins.',
               'asset_counts':dict(Counter(f['properties']['layer'] for f in features)),
               'geometry_convention':'WGS84 longitude and latitude, height in metres above local ground. Equipment polygons are simplified envelopes. End heights give wire attachment points. Internal device links encode electrical continuity; only jumpers and bus sections represent exposed conductors.',
               'design_scope':'Single-line representation. Positions, geometry and nameplate are synthetic. Nominal voltages are phase-to-phase kV. The transformer study supplies the T1 equivalent circuit and common-bus operating voltages. Conductor sag and breaker protection parameters remain open.',
               'features':features}
    validate(network, station, rows)
    return network, rows


def validate(network, station, rows):
    """Check envelopes, terminal attachment geometry and the two radial paths."""
    groups = defaultdict(dict)
    for feat in network['features']:
        p = feat['properties']
        if any(p['id'] in group for group in groups.values()):
            raise ValueError(f"Duplicate station feature {p['id']}")
        groups[p['layer']][p['id']] = feat
    equipment, terminals = groups['station_equipment'], groups['station_terminal']
    boundary = station['geometry']['coordinates'][0]
    for unit in equipment.values():
        p = unit['properties']
        ring = unit['geometry']['coordinates'][0]
        if any(not in_rect(point,boundary) for point in ring):
            raise ValueError(f"Station footprint does not contain {p['id']}")
        for terminal in p['terminal_ids']:
            point = terminals[terminal]
            if (not in_rect(point['geometry']['coordinates'],ring)
                    or not 0 < point['properties']['attachment_height_agl_m'] <= p['height_agl_m']):
                raise ValueError(f"Terminal outside equipment envelope: {terminal}")
    source = network['interfaces']['WH-TX01']['id']
    parents = {}
    for row in rows:
        child = row['to_node_id']
        if child in parents or child==source:
            raise ValueError(f'Non-radial station at {child}')
        parents[child] = row
    for node in terminals:
        visited = set()
        while node != source:
            if node in visited or node not in parents:
                raise ValueError(f'Disconnected station terminal {node}')
            visited.add(node)
            node = parents[node]['from_node_id']
    for feeder in ('F1','F2'):
        node = network['interfaces'][feeder]['id']
        devices = []
        while node != source:
            row = parents[node]
            if row['device_id']:
                devices.append(row['device_id'])
            node = row['from_node_id']
        if devices != ['SUB01-CB-'+feeder,'SUB01-B1','SUB01-T1','SUB01-CB-IN']:
            raise ValueError(f'Incorrect equipment path for {feeder}')


def in_rect(point, ring):
    xs,ys=zip(*ring)
    return min(xs)<=point[0]<=max(xs) and min(ys)<=point[1]<=max(ys)


def main(topology_only=False):
    town = json.loads(TOWNSHIP.read_text())
    station = next(f for f in town['features'] if f['properties'].get('id')==STATION)
    network, rows = build(station)
    if not topology_only:
        apply_station_flow(network, rows)
    NET.write_text(json.dumps(network,indent=2,ensure_ascii=False)+'\n')
    with REGISTER.open('w',newline='') as f:
        writer = csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    print(network['asset_counts'])


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--topology-only', action='store_true',
                        help='build station geometry before transformer study results are available')
    main(parser.parse_args().topology_only)
