"""Build West Hydro's fictional F1 mill service and its two customer-side load paths.

Run from any directory with Python 3.10+. The only geometry inputs are the existing
Draft 03 station, feeder guides, mill and hydraulic assets. Horizontal coordinates
use the same local metre grid and eight-decimal WGS84 output as the F2 release.
"""

import argparse
import json
import math
from collections import Counter
from pathlib import Path

from build_f2_services import csv_text, interp, lonlat, path_length, xy
from build_station_yard import SIZING, STATION, station_interfaces
from service_transformer_metadata import SCHEDULE, apply_service_ratings
from feeder_conductor_metadata import apply_conductor_study
from transformer_flow_metadata import apply_feeder_flow

HERE = Path(__file__).resolve().parent
TOWNSHIP = HERE.parent / 'Maps/Draft 03/Synthoria Draft 03.geojson'
MILL = 'SYN-MILL01'
METER = 'SYN-M-MILL01'
TRANSFORMER = 'F1-TX-MILL01'
SERVICE = 'F1-SP-MILL01'
SWITCH = 'F1-SW-MILL01'
CONTROLLER = 'F1-CTRL-PUMP01'
PLANT = 'F1-LOAD-PLANT01'
PUMP = 'F1-LOAD-PUMP01'
SITE_SIDE = 'mill_customer'
UTILITY = 'West Hydro'
PROFILE = 'Sawmill/Generated/faux-mill-minute-2015-2017.csv.gz'
PROCESS_COLUMNS = ['saw_line_kw', 'planer_kw', 'extraction_conveyors_kw', 'evening_secondary_kw',
                   'kilns_kw', 'maintenance_kw', 'site_services_kw']
PUMP_COLUMN = 'river_pump_kw'
BURIAL = 0.8
SPAN_TARGET = 52.0
PRIMARY_AGL = 11.0
CABINET_BUSHING = 0.8
METER_AGL = 1.5


def feature(ident, layer, geometry, ownership, **properties):
    return {'type': 'Feature', 'properties': {
        'id': ident, 'layer': layer, 'feeder_id': 'F1', 'geometry_basis': 'Synthetic design',
        'system_side': ownership, **properties,
    }, 'geometry': geometry}


def offset(origin, east, north):
    x, y = xy(origin)
    return lonlat((x + east, y + north))


def towards(start, end, metres):
    """Offset a drawing distance from start toward end, retaining the original bearing."""
    a, b = xy(start), xy(end)
    length = math.dist(a, b)
    if not 0 < metres < length:
        raise ValueError('Proposed riser lies outside the mill tap')
    return lonlat(interp(a, b, metres / length))


def point(ident, layer, coordinates, ownership, **properties):
    return feature(ident, layer, {'type': 'Point', 'coordinates': coordinates},
                   ownership, **properties)


def line(ident, layer, coordinates, source, destination, from_height, to_height, ownership,
         *, branch='F1-MILL', underground=False, **properties):
    installation = 'underground' if underground else 'overhead'
    vertical = {}
    if underground:
        vertical = {
            'burial_depth_m': BURIAL,
            'z_profile': 'Vertical transition at each endpoint. Cable runs at burial depth below local ground between endpoints.',
        }
    return feature(ident, layer, {'type': 'LineString', 'coordinates': coordinates}, ownership,
                   branch_id=branch, from_node_id=source, to_node_id=destination,
                   installation=installation, length_m=round(path_length([xy(pt) for pt in coordinates]), 2),
                   from_attachment_height_agl_m=from_height, to_attachment_height_agl_m=to_height,
                   **vertical, **properties)


def build_primary(trunk, tap, riser, takeoff):
    """Preserve bends and the tap junction; subdivide straight routes into supported spans."""
    poles, spans = [], []
    start_node = takeoff['id']
    start = takeoff['coordinates']
    for branch, coords in [('F1', trunk), ('F1-MILL', [tap[0], riser])]:
        for a, b in zip(coords, coords[1:]):
            if poles and a != start:
                raise ValueError('F1 source branches must meet at a single coordinate')
            span_count = math.ceil(math.dist(xy(a), xy(b)) / SPAN_TARGET)
            for n in range(1, span_count + 1):
                end = b if n == span_count else lonlat(interp(xy(a), xy(b), n / span_count))
                sequence = len(poles) + 1
                pole = f'F1-POLE-{sequence:03d}'
                span = f'F1-SPAN-{sequence:03d}'
                role = ('terminal_riser' if end == riser else 'mill_service_tap' if end == tap[0]
                        else 'angle' if end in trunk[1:-1] else 'line')
                branches = ['F1', 'F1-MILL'] if end == tap[0] else [branch]
                poles.append(point(pole, 'distribution_pole', end, 'utility', operator=UTILITY,
                                   primary_nominal_kv_ll=takeoff['nominal_kv_ll'],
                                   branch_ids=branches, support_role=role, height_agl_m=12.5,
                                   attachment_height_agl_m=PRIMARY_AGL))
                # The guide preserves the sequence of existing poles. The first
                # physical span starts at the outgoing attachment inside the yard.
                from_height = takeoff['attachment_height_agl_m'] if sequence == 1 else PRIMARY_AGL
                spans.append(line(span, 'primary_span', [start, end], start_node, pole,
                                  from_height, PRIMARY_AGL, 'utility', branch=branch, operator=UTILITY,
                                  nominal_kv_ll=takeoff['nominal_kv_ll']))
                start, start_node = end, pole
    return poles, spans


def build(township):
    inputs = {f['properties'].get('id'): f for f in township['features']
              if f['properties']['layer'] in {'schematic_feeder', 'facility', 'water_pump',
                                              'water_connection', 'water_intake'}}
    station = inputs[STATION]['properties']['station_center']
    takeoff = station_interfaces(station)['F1']
    facility = inputs[MILL]
    mill_ring = facility['geometry']['coordinates'][0]
    mill_sw = [min(p[0] for p in mill_ring), min(p[1] for p in mill_ring)]
    trunk = inputs['F1']['geometry']['coordinates']
    tap = inputs['F1-MILL']['geometry']['coordinates']
    if trunk[0] != station or trunk[-1] != tap[0] or len(tap) != 2:
        raise ValueError('F1 requires the continuous Draft 03 station-to-mill guide')
    intake_id = facility['properties']['water_intake_id']
    water_link = inputs['MILL-RIV-CON01']['properties']
    if water_link['origin_id'] != intake_id:
        raise ValueError('Hydraulic link does not match the intake assigned to Faux Mill')
    hydraulic_id = water_link['destination_id']
    hydraulic = inputs[hydraulic_id]
    water_meter = facility['properties']['water_meter_id']
    if hydraulic['properties']['water_meter_id'] != water_meter:
        raise ValueError('Mill and pump water-meter identifiers disagree')
    pump_position = hydraulic['geometry']['coordinates']
    tx_position = tap[-1]
    riser_position = towards(tx_position, tap[0], 72.0)
    meter_position = offset(tx_position, 0, -11)
    switch_position = offset(tx_position, 9, -12)
    # West wall of the east processing building in the Draft 03 freight-yard drawing.
    plant_position = offset(mill_sw, 156, 142)
    controller_position = offset(pump_position, -6, -3)
    poles, spans = build_primary(trunk, tap, riser_position, takeoff)
    riser = poles[-1]['properties']['id']
    data_join = dict(customer_id=MILL, meter_id=METER, service_point_id=SERVICE)
    mill_assets = [
        line('F1-PRI-MILL01', 'primary_cable', [riser_position, tx_position], riser, TRANSFORMER,
             PRIMARY_AGL, CABINET_BUSHING, 'utility', underground=True, operator=UTILITY,
             nominal_kv_ll=takeoff['nominal_kv_ll']),
        point(TRANSFORMER, 'distribution_transformer', tx_position, 'utility', mounting='ground_pad',
              primary_circuit_nominal_kv_ll=takeoff['nominal_kv_ll'],
              branch_id='F1-MILL', operator=UTILITY, height_agl_m=1.9,
              primary_attachment_agl_m=CABINET_BUSHING, secondary_attachment_agl_m=CABINET_BUSHING,
              customer_ids=[MILL], primary_cable_id='F1-PRI-MILL01', service_drop_id='F1-DROP-MILL01'),
        line('F1-DROP-MILL01', 'service_drop', [tx_position, meter_position], TRANSFORMER, SERVICE,
             CABINET_BUSHING, METER_AGL, 'utility', underground=True, operator=UTILITY,
             transformer_id=TRANSFORMER, customer_id=MILL, meter_id=METER),
        point(SERVICE, 'service_point', meter_position, 'meter_boundary', operator=UTILITY,
              branch_id='F1-MILL', customer_id=MILL, facility_id=MILL, meter_id=METER,
              billing_meter=True, service_drop_id='F1-DROP-MILL01', transformer_id=TRANSFORMER,
              terminal_type='mill revenue meter cabinet', attachment_height_agl_m=METER_AGL,
              meter_height_agl_m=METER_AGL, height_agl_m=1.9, profile_path=PROFILE,
              profile_column='total_kw'),
        point(SWITCH, 'customer_switchgear', switch_position, SITE_SIDE, **data_join,
              branch_id='F1-MILL', equipment_role='main_switchboard', mounting='ground_cabinet',
              height_agl_m=2.1, attachment_height_agl_m=CABINET_BUSHING),
        point(CONTROLLER, 'customer_switchgear', controller_position, SITE_SIDE, **data_join,
              branch_id='F1-MILL', equipment_role='pump_controller', mounting='ground_cabinet',
              height_agl_m=1.6, attachment_height_agl_m=CABINET_BUSHING),
        point(PLANT, 'customer_load', plant_position, SITE_SIDE, **data_join, branch_id='F1-MILL',
              equipment_role='plant_load_group', terminal_type='processing building wall terminal',
              attachment_height_agl_m=1.2, profile_path=PROFILE, profile_columns=PROCESS_COLUMNS),
        point(PUMP, 'customer_load', pump_position, SITE_SIDE, **data_join, branch_id='F1-MILL',
              equipment_role='river_pump_load_group', terminal_type='pump motor connection',
              attachment_height_agl_m=1.0, equipment_id=hydraulic_id, water_intake_id=intake_id,
              water_meter_id=water_meter, profile_path=PROFILE, profile_columns=[PUMP_COLUMN]),
    ]
    # Route customer circuits between the drawn processing buildings and around
    # the north side of the east building, well above the southern freight yard.
    pump_y = xy(offset(tx_position, 0, 69))[1]
    pump_bends = [lonlat((xy(pt)[0], pump_y)) for pt in (switch_position, controller_position)]
    conductors = [
        ('F1-CBL-MAIN01', SERVICE, SWITCH, [meter_position, switch_position], METER_AGL, CABINET_BUSHING),
        ('F1-CBL-PLANT01', SWITCH, PLANT,
         [switch_position, offset(tx_position, 14, -5), offset(mill_sw, 152.5, 142), plant_position],
         CABINET_BUSHING, 1.2),
        ('F1-CBL-PUMP01', SWITCH, CONTROLLER,
         [switch_position, *pump_bends, controller_position], CABINET_BUSHING, CABINET_BUSHING),
        ('F1-CBL-MOTOR01', CONTROLLER, PUMP, [controller_position, pump_position], CABINET_BUSHING, 1.0),
    ]
    for ident, start, end, coords, from_height, to_height in conductors:
        mill_assets.append(line(ident, 'customer_circuit', coords, start, end, from_height,
                                to_height, SITE_SIDE, underground=True, **data_join))
    assets = poles + spans + mill_assets
    counts = dict(Counter(f['properties']['layer'] for f in assets))
    network = {
        'type': 'FeatureCollection', 'name': 'West Hydro F1 distribution network and Faux Mill internal circuits',
        'description': 'Synthetic radial network from the station through one mill billing meter to two mill load groups.',
        'substation_id': STATION, 'source_node_id': takeoff['id'],
        'primary_nominal_kv_ll': takeoff['nominal_kv_ll'], 'sizing_record': SIZING.name,
        'service_transformer_sizing_record': SCHEDULE.name,
        'source_node': {**takeoff, 'description': 'Outgoing F1 line terminal at the West Hydro substation'},
        'customer_id': MILL, 'billing_meter_id': METER, 'asset_counts': counts,
        'design_assumptions': {
            'coordinates': 'Two-dimensional WGS84 longitude and latitude. Use horizontal metre lengths on the township grid and heights relative to the ground at each point.',
            'primary': f"52 m maximum design span. Poles stand 12.5 m above ground with 11 m attachments. The station takeoff is at {takeoff['attachment_height_agl_m']:g} m. Primary transitions underground on the terminal riser in the north mill yard.",
            'transformer': 'One ground-pad transformer at the end of the mapped F1-MILL tap. Primary and secondary connect at the named transformer node, with terminal heights in its properties.',
            'circuits': 'Underground runs have 0.8 m scenario burial depth. Descend from the source attachment, follow the cable below local ground, then rise at the destination. Heights at equipment and depth on the buried route are distinct.',
            'metering': 'One billing service (total_kw). The mill switchboard splits to the seven non-pump components and one aggregate river_pump_kw component. The hydraulic withdrawal meter reports water volume.',
            'scope': 'The three-phase pad-mounted unit supplies the mill billing meter. Plant and pump cables downstream of that meter carry the upstream service voltage reference. Their conductor sizing and losses, motor starting and individual load nameplates are outside the feeder study.',
        }, 'features': assets,
    }
    service = dict(customer_id=MILL, meter_id=METER, building_id='', parcel_id='', facility_id=MILL,
                   feeder_id='F1', branch_id='F1-MILL', source_node_id=takeoff['id'],
                   primary_route_ids='F1|F1-MILL', primary_span_ids='|'.join(f['properties']['id'] for f in spans),
                   transformer_id=TRANSFORMER, transformer_pole_id='', secondary_span_ids='',
                   service_pole_id='', service_drop_id='F1-DROP-MILL01', service_point_id=SERVICE,
                   primary_cable_ids='F1-PRI-MILL01', riser_pole_id=riser, substation_id=STATION)
    loads = []
    for terminal, columns, circuit_ids, equipment, withdrawal in [
        (PLANT, PROCESS_COLUMNS, ['F1-CBL-MAIN01','F1-CBL-PLANT01'], '', ''),
        (PUMP, [PUMP_COLUMN], ['F1-CBL-MAIN01','F1-CBL-PUMP01','F1-CBL-MOTOR01'], hydraulic_id, water_meter),
    ]:
        loads.append(dict(**data_join, feeder_id='F1', customer_circuit_ids='|'.join(circuit_ids),
                          load_terminal_id=terminal, profile_path=PROFILE, profile_columns='|'.join(columns),
                          included_in_column='total_kw', equipment_id=equipment, water_meter_id=withdrawal))
    apply_service_ratings('F1', assets, [service], loads)
    return network, [service], loads


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--topology-only', action='store_true',
                        help='build fresh geometry and service paths before running the conductor study')
    args = parser.parse_args()
    network, service_rows, load_rows = build(json.loads(TOWNSHIP.read_text()))
    if not args.topology_only:
        apply_conductor_study(network, service_rows)
        apply_feeder_flow(network, service_rows)
    (HERE/'F1 distribution network.geojson').write_text(json.dumps(network, ensure_ascii=False, indent=2)+'\n')
    (HERE/'F1 service connections.csv').write_text(csv_text(service_rows))
    (HERE/'F1 mill load connections.csv').write_text(csv_text(load_rows))
    print(network['asset_counts'])
