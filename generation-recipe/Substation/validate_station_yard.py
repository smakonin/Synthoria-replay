"""Independently check the released yard, its three physical joins and customer traces.

Run from any directory with Python 3.10+. This reads the generated release files;
it does not call a builder or depend on the builders' equipment layout tables.
"""
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from validate_f2_network import boundary_distance, check, coords, inside, props, rows, unique, xy
from validate_transformer_metadata import compare_release

HERE = Path(__file__).resolve().parent
TOWN = HERE.parent/'Maps/Draft 03/Synthoria Draft 03.geojson'
STATION = 'SYN-SUB01'
LAYERS = {'station_equipment','station_terminal','station_connection'}


def assets(document, label):
    return unique(((props(f)['id'], f) for f in document['features'] if 'id' in props(f)),label)


def in_envelope(point, ring):
    return inside(point,ring) or boundary_distance(point,ring) < .002


def check_yard(release, base, csv_rows):
    yard = assets(release,'station asset')
    embedded = {key:f for key,f in base.items() if props(f)['layer'] in LAYERS}
    check(yard == embedded,'Township and dedicated station features differ')
    groups = {layer:{k:f for k,f in yard.items() if props(f)['layer']==layer} for layer in LAYERS}
    eq = groups['station_equipment']
    terms = groups['station_terminal']
    links = groups['station_connection']
    check(release['asset_counts'] == {k:len(g) for k,g in groups.items()},'Station inventory differs')
    check(len(eq)==8 and len(terms)==14 and len(links)==13,'Incomplete station inventory')
    check(Counter(props(f)['equipment_type'] for f in eq.values())=={
        'incoming_gantry':1,'incoming_breaker':1,'distribution_bus':1,'power_transformer':1,
        'feeder_breaker':2,'feeder_gantry':2},'Station equipment roles differ')
    station = base[STATION]
    extent = coords(station)[0]
    check(release['station_id']==STATION and release['station_center']==props(station)['station_center'],
          'Incorrect station footprint or centre')
    for k, unit in eq.items():
        p = props(unit)
        ring = coords(unit)[0]
        check(unit['geometry']['type']=='Polygon' and len(ring)==5 and ring[0]==ring[-1] and
              all(in_envelope(pt,extent) for pt in ring) and in_envelope(p['center_coordinates'],ring),
              f'{k}: invalid physical envelope')
        check(p['footprint_east_west_m']>0 and p['footprint_north_south_m']>0 and
              0<=p['body_base_height_agl_m']<p['body_top_height_agl_m']<=p['height_agl_m'],
              f'{k}: inconsistent envelope dimensions or elevation')
        owned = {i for i,t in terms.items() if props(t)['equipment_id']==k}
        check(owned and sorted(owned)==sorted(p['terminal_ids']),f'{k}: terminal membership differs')
    for k, term in terms.items():
        p = props(term)
        owner = eq[p['equipment_id']]
        check(term['geometry']['type']=='Point' and in_envelope(coords(term),coords(owner)[0]) and
              0<p['attachment_height_agl_m']<=props(owner)['height_agl_m'],f'{k}: misplaced terminal')
    table = unique(((r['connection_id'],r) for r in csv_rows),'station connection row')
    check(set(table)==set(links),'Station register omits or adds connections')
    seen_terminals = set()
    for k,link in links.items():
        p = props(link)
        a,b = (terms[p[n]] for n in ('from_node_id','to_node_id'))
        ap,bp = props(a),props(b)
        seen_terminals.update((ap['id'],bp['id']))
        line = coords(link)
        check(link['geometry']['type']=='LineString' and len(line)>=2 and line[0]==coords(a) and line[-1]==coords(b) and
              all(in_envelope(pt,extent) for pt in line),f'{k}: geometry does not join its terminals')
        length = sum(math.dist(xy(i),xy(j)) for i,j in zip(line,line[1:]))
        check(length>0 and abs(p['length_m']-length)<.003 and
              p['from_attachment_height_agl_m']==ap['attachment_height_agl_m'] and
              p['to_attachment_height_agl_m']==bp['attachment_height_agl_m'],f'{k}: incorrect length or height')
        kind = p['connection_type']
        if kind=='overhead_jumper':
            check(ap['equipment_id']!=bp['equipment_id'] and p['render_role']=='conductor',f'{k}: invalid jumper')
        else:
            check(p['equipment_id']==ap['equipment_id']==bp['equipment_id'],f'{k}: device link crosses equipment')
            owner = props(eq[p['equipment_id']])
            expected = {'breaker_path':('incoming_breaker','feeder_breaker'),
                        'transformer_path':('power_transformer',),'bus_section':('distribution_bus',)}
            check(owner['equipment_type'] in expected[kind],f'{k}: connection role conflicts with equipment')
            if kind=='breaker_path':
                check(owner['default_state']==p['default_state']=='closed',f'{k}: inconsistent normal breaker state')
        if kind=='transformer_path':
            check((ap['voltage_domain'],bp['voltage_domain'])==('transmission','distribution'),
                  f'{k}: transformer does not connect the two voltage domains')
        else:
            check(ap['voltage_domain']==bp['voltage_domain'],f'{k}: conductor spans voltage domains')
        r = table[k]
        for field in ('from_node_id','to_node_id','connection_type','station_id','default_state','feeder_id'):
            check(r[field]==p.get(field,''),f'{k}: CSV {field} differs from geometry')
        check(r['from_equipment_id']==ap['equipment_id'] and r['to_equipment_id']==bp['equipment_id'] and
              r['device_id']==p.get('equipment_id','') and
              r['from_external_asset_id']==ap.get('external_asset_id','') and
              r['to_external_asset_id']==bp.get('external_asset_id',''),f'{k}: wrong CSV equipment or external join')
    check(seen_terminals==set(terms),'Isolated station terminal')
    return links,terms


def check_interfaces(release, terms, base, feeders):
    ports = release['interfaces']
    check(set(ports)=={'WH-TX01','F1','F2'},'Station must have one incoming and two outgoing interfaces')
    check(len({port['id'] for port in ports.values()})==len({tuple(port['coordinates']) for port in ports.values()})==3,
          'Line and feeder ports must be distinct in topology and position')
    s=props(base[STATION])
    check(s['incoming_transmission_id']=='WH-TX01' and s['incoming_terminal_id']==ports['WH-TX01']['id']
          and s['incoming_breaker_id']=='SUB01-CB-IN' and s['power_transformer_id']=='SUB01-T1'
          and s['distribution_bus_id']=='SUB01-B1', 'Station facility asset joins differ')
    for name,port in ports.items():
        term = terms[port['id']]
        p = props(term)
        check(coords(term)==port['coordinates'] and p['equipment_id']==port['equipment_id'] and
              p['external_asset_id']==port['external_asset_id'] and
              p['attachment_height_agl_m']==port['attachment_height_agl_m'],f'{name}: interface and terminal differ')
        record = base[port['external_asset_id']]
        q = props(record)
        if name=='WH-TX01':
            tower=base[q['tower_ids'][-1]]
            span=q['receiving_span']
            check(q['id']==name and q['layer']=='transmission_line' and q['receiving_substation_id']==STATION and
                  q['from_node_id']==q['source_node']['id'] and q['source_node']['coordinates']==coords(record)[0] and
                  q['to_node_id']==q['receiving_terminal_id']==span['to_terminal_id']==port['id'] and
                  q['receiving_equipment_id']==p['equipment_id'] and coords(record)[-1]==coords(term) and
                  q['to_attachment_height_agl_m']==p['attachment_height_agl_m']==span['to_attachment_height_agl_m'] and
                  props(tower)['id']==span['from_tower_id'] and coords(tower)==coords(record)[-2] and
                  props(tower)['attachment_height_agl_m']==span['from_attachment_height_agl_m'] and
                  abs(math.dist(xy(coords(tower)),xy(coords(term)))-span['horizontal_length_m'])<.02,
                  'Transmission line misses its last tower or receiving gantry')
        else:
            network = feeders[name]
            check(network['source_node_id']==port['id'] and network['substation_id']==STATION and
                  all(network['source_node'][key]==v for key,v in port.items()) and
                  q['layer']=='primary_span' and q['feeder_id']==name and q['from_node_id']==port['id'] and
                  coords(record)[0]==coords(term) and q['from_attachment_height_agl_m']==p['attachment_height_agl_m'] and
                  s['feeder_takeoff_node_ids'][name]==port['id'] and s['feeder_takeoff_span_ids'][name]==q['id'] and
                  s['feeder_breaker_ids'][name]=='SUB01-CB-'+name and
                  coords(base[q['to_node_id']])==coords(record)[-1], f'{name}: first span misses its physical port')


def check_ratings(yard, base, feeders, terminals, connections, csv_rows):
    record = HERE/'West Hydro transformer sizing.json'
    study = json.loads(record.read_text())
    design = study['electrical_design']
    high = design['transmission_nominal_kv_ll']
    low = design['feeder_nominal_kv_ll']['F1']
    rating = design['transformer_nameplate_mva']
    check(set(design['feeder_nominal_kv_ll'])=={'F1','F2'} and
          low==design['feeder_nominal_kv_ll']['F2'] and 0<low<high and rating>0 and
          all(math.isfinite(v) for v in (high,low,rating)), 'Invalid single-bus step-down specification')
    screen = study['capacity_screen']
    loss = screen['loss_allowance_fraction_of_customer_load']
    pf = screen['assumed_common_lagging_power_factor']
    target = screen['normal_loading_target_fraction']
    check(screen['F1_kw']>0 and screen['F2_kw']>0 and loss>=0 and 0<pf<=1 and 0<target<=1,
          'Invalid feeder load or design allowance')
    customer_kw = screen['F1_kw']+screen['F2_kw']
    station_kw = customer_kw*(1+loss)
    apparent_mva = station_kw/(1000*pf)
    required = apparent_mva/target
    check(math.isclose(customer_kw,screen['combined_customer_kw'],abs_tol=2e-6) and
          math.isclose(station_kw,screen['station_design_kw'],abs_tol=2e-6) and
          math.isclose(apparent_mva,screen['design_apparent_mva'],abs_tol=2e-6) and
          math.isclose(required,screen['minimum_nameplate_mva_at_target'],abs_tol=2e-6) and
          rating==screen['selected_nameplate_mva'] and rating>=required,
          'T1 nameplate and combined-feeder sizing calculation do not reconcile')
    check(yard['sizing_record']==record.name and yard['electrical_design']==design and
          props(base[STATION])['electrical_design']==design, 'Station rating and sizing record differ')
    check(props(base['WH-TX01'])['nominal_kv_ll']==high and
          props(base['WH-TX01'])['receiving_span']['nominal_kv_ll']==high,
          'Incoming transmission line voltage differs from station design')
    for name, port in yard['interfaces'].items():
        expected = high if name=='WH-TX01' else low
        check(port['nominal_kv_ll']==expected, f'{name}: wrong station interface voltage')
    for node, term in terminals.items():
        p=props(term)
        check(p['nominal_kv_ll']=={'transmission':high,'distribution':low}[p['voltage_domain']],
              f'{node}: voltage differs from its domain')
    for f in yard['features']:
        p=props(f)
        if p['layer']!='station_equipment':
            continue
        if p['equipment_type']=='power_transformer':
            check((p['high_side_nominal_kv_ll'],p['low_side_nominal_kv_ll'],p['nameplate_mva'])==
                  (high,low,rating), 'T1 winding voltages or nameplate differ from the sizing record')
        else:
            check(all(p['nominal_kv_ll']==props(terminals[n])['nominal_kv_ll'] for n in p['terminal_ids']),
                  f"{p['id']}: equipment voltage differs from terminal")
    for r in csv_rows:
        p=props(connections[r['connection_id']])
        for end in ('from','to'):
            field=end+'_nominal_kv_ll'
            check(p[field]==float(r[field])==props(terminals[p[end+'_node_id']])['nominal_kv_ll'],
                  f"{r['connection_id']}: {end} voltage differs at terminal or in CSV")
        check((p['from_nominal_kv_ll']!=p['to_nominal_kv_ll'])==(p['connection_type']=='transformer_path'),
              f"{r['connection_id']}: unexpected station voltage transition")
    for name, net in feeders.items():
        check(net['primary_nominal_kv_ll']==low and net['sizing_record']==record.name and
              props(base[name])['nominal_kv_ll']==low, f'{name}: primary voltage differs at feeder')
        for f in net['features']:
            p=props(f)
            layer=p['layer']
            if layer in ('primary_span','primary_cable'):
                check(p['nominal_kv_ll']==low,f"{p['id']}: primary conductor voltage differs")
            elif layer=='distribution_pole':
                check(p['primary_nominal_kv_ll']==low, f"{p['id']}: wrong primary attachment voltage")
            elif layer=='distribution_transformer':
                check(p['primary_circuit_nominal_kv_ll']==low, f"{p['id']}: wrong transformer supply circuit voltage")
            else:
                check(p.get('nominal_kv_ll')!=low, f"{p['id']}: primary voltage assigned to a secondary service")
    return {'transmission_nominal_kv_ll':high,'common_bus_nominal_kv_ll':low,'t1_nameplate_mva':rating}


def descendants(children, root, excluded=None):
    reached = {root}
    todo = [root]
    while todo:
        for child,edge in children.get(todo.pop(),[]):
            if edge!=excluded:
                check(child not in reached,f'Cycle or repeated source path at {child}')
                reached.add(child)
                todo.append(child)
    return reached


def check_customers(base, feeders, links, ports):
    # Join only actual feeder circuit assets and station edges. Co-location of
    # equipment never creates a connection (including two transformers on a map).
    tx = base['WH-TX01']
    upstream = props(tx)['from_node_id']
    all_edges = [tx,*links.values()]
    meters = {}
    for key,network in feeders.items():
        for f in network['features']:
            p = props(f)
            check(base.get(p['id'])==f,f"{p['id']}: feeder export differs from township")
            if 'from_node_id' in p and 'to_node_id' in p:
                all_edges.append(f)
            if p['layer']=='service_point':
                check(p['meter_id'] not in meters,f"Repeated meter {p['meter_id']}")
                meters[p['meter_id']]=(key,p['customer_id'],p['id'])
    reg = rows(HERE/'feeder-customers.csv')
    expected = {(r['electric_meter_id'],r['feeder_id'],r['customer_id']) for r in reg}
    check(len(meters)==len(expected)==len(reg)==59 and
          {(m,f,c) for m,(f,c,_) in meters.items()}==expected,'Station meter/customer population differs')
    outgoing = defaultdict(list)
    parents = {}
    for edge in all_edges:
        p = props(edge)
        a,b = p['from_node_id'],p['to_node_id']
        check(a!=b and b not in parents and b!=upstream,f'Multiple feeds or loop at {b}')
        outgoing[a].append((b,p['id']))
        parents[b] = (a,p['id'])
    normal = descendants(outgoing,upstream)
    check(normal==set(parents)|{upstream},'An electrical path is disconnected from the incoming line')
    station_breakers = {props(edge)['equipment_id']:props(edge)['id'] for edge in links.values()
                        if props(edge)['connection_type']=='breaker_path'}
    check(set(station_breakers)=={'SUB01-CB-IN','SUB01-CB-F1','SUB01-CB-F2'},'Wrong breaker inventory')
    station_graph = {key for key in links}
    site_pump = 'F1-LOAD-PUMP01'
    for meter,(feeder,_,point) in meters.items():
        current = point
        route = []
        while current!=upstream:
            current,edge = parents[current]
            route.append(edge)
        route.reverse()
        yard_route = [i for i in route if i in station_graph]
        kinds = [props(links[i])['connection_type'] for i in yard_route]
        held = [props(links[i]).get('equipment_id') for i in yard_route if props(links[i]).get('equipment_id')]
        check(kinds==['overhead_jumper','breaker_path','overhead_jumper','transformer_path','overhead_jumper',
                      'bus_section','overhead_jumper','breaker_path','overhead_jumper'] and
              held==['SUB01-CB-IN','SUB01-T1','SUB01-B1','SUB01-CB-'+feeder] and
              route[0]=='WH-TX01' and ports[feeder]['external_asset_id']==route[1+len(yard_route)],
              f'{meter}: incorrect station equipment or feeder on its path')
    group = {feeder:{p for f,_,p in meters.values() if f==feeder} for feeder in feeders}
    check(len(group['F1'])==1 and len(group['F2'])==58,'Incorrect feeder service counts')
    # In a radial model a single open breaker must affect exactly its assigned circuit.
    consumer_points = group['F1']|group['F2']
    for name,expected_connected in [('IN',set()),('F1',group['F2']),('F2',group['F1'])]:
        seen = descendants(outgoing,upstream,station_breakers['SUB01-CB-'+name])
        check(seen&consumer_points==expected_connected,f'Unexpected customer paths through breaker {name}')
        check((site_pump in seen)==(name=='F2'),f'Wrong pump isolation for breaker {name}')
    mill_service = meters['SYN-M-MILL01'][2]
    pump_path = descendants(outgoing,mill_service)
    check(site_pump in pump_path and props(base[site_pump])['equipment_id']=='MILL-PUMP01' and
          props(base[site_pump])['meter_id']=='SYN-M-MILL01' and pump_path&consumer_points=={mill_service},
          'Pump load does not join the sole F1 billing meter')
    return {'registered_meters':len(meters), 'F1_meters':len(group['F1']), 'F2_meters':len(group['F2']),
            'mill_pump_terminals':1}


def main():
    yard = json.loads((HERE/'West Hydro station network.geojson').read_text())
    town = json.loads(TOWN.read_text())
    base = assets(town,'township asset ID')
    feeders = {f:json.loads((HERE/f'{f} distribution network.geojson').read_text()) for f in ('F1','F2')}
    connections = rows(HERE/'West Hydro station connections.csv')
    links,terms = check_yard(yard,base,connections)
    check_interfaces(yard,terms,base,feeders)
    ratings = check_ratings(yard,base,feeders,terms,links,connections)
    counts = check_customers(base,feeders,links,yard['interfaces'])
    transformer_checks = compare_release(yard, town, feeders, connections)
    print(json.dumps({**yard['asset_counts'], **counts, **ratings, **transformer_checks},indent=2))


if __name__=='__main__':
    main()
