"""Build the synthetic F2 network and the customer-to-network register from Draft 03.

Run with Python 3.10+ from any directory. Outputs use 2D WGS84 coordinates.
Geometry length_m is horizontal; electrical_length_m includes the modelled vertical
transitions. Named heights are relative to local ground.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
from collections import Counter, defaultdict, deque
from functools import lru_cache
from pathlib import Path

from build_f2_primary import build_primary
from build_station_yard import SIZING, STATION, electrical_design, station_interfaces
from service_transformer_metadata import SCHEDULE, apply_service_ratings
from feeder_conductor_metadata import apply_conductor_study
from transformer_flow_metadata import apply_feeder_flow

HERE = Path(__file__).resolve().parent
MAP = HERE.parent / 'Maps/Draft 03/Synthoria Draft 03.geojson'
REGISTER = HERE / 'feeder-customers.csv'
NETWORK = HERE / 'F2 distribution network.geojson'
CONNECTIONS = HERE / 'F2 service connections.csv'

# Project metre grid used to generate the original footprints.
LON, LAT = -117.54, 49.438
LON_M, LAT_M = 111_320 * math.cos(math.radians(LAT)), 111_220
GROUP_LIMIT = 5
MAX_DROP = 40.0
LV_HEIGHT = 7.2
METER_HEIGHT = 1.5


def xy(coord):
    return ((coord[0] - LON) * LON_M, (coord[1] - LAT) * LAT_M)


def lonlat(point):
    return [round(LON + point[0] / LON_M, 8), round(LAT + point[1] / LAT_M, 8)]


def interp(a, b, t):
    return tuple(u + (v - u) * t for u, v in zip(a, b))


def mean(points):
    return tuple(sum(v) / len(points) for v in zip(*points))


def path_length(points):
    return sum(math.dist(a, b) for a, b in zip(points, points[1:]))


def indexed(features, layer):
    return {f['properties']['id']: f for f in features if f['properties']['layer'] == layer}


def feature(layer, asset, geometry, coords, **attributes):
    return {'type': 'Feature', 'properties': {'id': asset, 'layer': layer, 'feeder_id': 'F2',
            'geometry_basis': 'Synthetic design', **attributes},
            'geometry': {'type': geometry, 'coordinates': coords}}


def point_inside(point, ring):
    x, y = point
    inside = False
    for (ax, ay), (bx, by) in zip(ring, ring[1:]):
        if (ay > y) != (by > y) and x < ax + (y-ay) * (bx-ax) / (by-ay):
            inside = not inside
    return inside


def crosses_interior(a, b, ring):
    """Check open segment against an arbitrary simple ring, allowing a wall endpoint."""
    xs, ys = zip(*ring)
    if (max(a[0], b[0]) <= min(xs) or min(a[0], b[0]) >= max(xs)
            or max(a[1], b[1]) <= min(ys) or min(a[1], b[1]) >= max(ys)):
        return False
    dx, dy = b[0]-a[0], b[1]-a[1]
    cuts = [0., 1.]
    for c, d in zip(ring, ring[1:]):
        ex, ey = d[0]-c[0], d[1]-c[1]
        den = dx*ey - dy*ex
        if abs(den) < 1e-9:
            continue
        qx, qy = c[0]-a[0], c[1]-a[1]
        t, u = (qx*ey - qy*ex)/den, (qx*dy - qy*dx)/den
        if 0 < t < 1 and 0 <= u <= 1:
            cuts.append(t)
    cuts.sort()
    return any((t-s)*math.dist(a,b) > 0.003 and point_inside(interp(a,b,(s+t)/2),ring)
               for s,t in zip(cuts,cuts[1:]))


def tree_paths(spans, start):
    """Parent links in a radial network, independent of feature ordering."""
    edges = defaultdict(list)
    for s in spans:
        p = s['properties']
        a, b = p['from_node_id'], p['to_node_id']
        edges[a].append((b, p['id']))
        edges[b].append((a, p['id']))
    visited = {start: (None, None)}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        for other, span in edges[node]:
            if other == visited[node][0]:
                continue
            if other in visited:
                raise ValueError(f'Cycle in radial distribution network at {span}')
            visited[other] = (node, span)
            queue.append(other)
    if set(edges) != set(visited):
        raise ValueError('Disconnected distribution network')
    return visited


def upstream_path(parents, node):
    result = []
    while parents[node][0] is not None:
        node, edge = parents[node]
        result.append(edge)
    return result[::-1]


def frontage_candidates(parcel, street):
    edges = list(zip(parcel, parcel[1:]))
    a, b = min(edges, key=lambda edge: math.dist(mean(edge), street))
    centre = mean(parcel[:-1])
    return [interp(interp(a,b,t),centre,.06) for t in (.08,.25,.5,.75,.92)]


def residential_route(poles, wall, parcel, street, obstacles):
    """Pick a near street pole with a clear path to a wall, with in-parcel bends if needed."""
    centre = mean(wall[:-1])
    candidates = sorted(poles, key=lambda k: (math.dist(poles[k],centre),k))[:5]
    entries = frontage_candidates(parcel, street)
    walls = list(zip(wall,wall[1:]))
    best = None
    for pole in candidates:
        start = poles[pole]
        if best and math.dist(start,centre) - max(math.dist(c,centre) for c in wall) > best[0]:
            continue
        for via in [None, *entries]:
            prefix = [start] if via is None else [start,via]
            if via and any(crosses_interior(start,via,g) for g in obstacles):
                continue
            source = prefix[-1]
            for a,b in walls:
                dx,dy = b[0]-a[0], b[1]-a[1]
                near = ((source[0]-a[0])*dx + (source[1]-a[1])*dy)/(dx*dx+dy*dy)
                for t in sorted({.18,.5,.82,max(.12,min(.88,near))}):
                    end = interp(a,b,t)
                    route = prefix + [end]
                    cost = path_length(route) + (6 if via else 0)
                    if best and cost >= best[0]:
                        continue
                    if any(crosses_interior(source,end,g) for g in obstacles):
                        continue
                    best = (cost,pole,route)
    if not best:
        raise ValueError('No frontage approach with a clear path to the wall')
    return best[1:]


def stationing(points, point):
    """Nearest projected chainage, used to order customers along their own street."""
    result = (float('inf'), 0.)
    chainage = 0.
    for a,b in zip(points, points[1:]):
        dx,dy=b[0]-a[0],b[1]-a[1]
        length=math.hypot(dx,dy)
        if not length:
            continue
        t=max(0.,min(1.,((point[0]-a[0])*dx+(point[1]-a[1])*dy)/length**2))
        result=min(result,(math.dist(point,interp(a,b,t)),chainage+t*length))
        chainage+=length
    return result[1]


def residential_groups(members, poles, street):
    """Keep homes using the same drop pole together. Minimize banks, then LV distance."""
    by_pole=defaultdict(list)
    for m in members:
        by_pole[m['anchor']].append(m)
    pos={k:stationing(street,poles[k]) for k in by_pole}
    ordered=sorted(by_pole,key=lambda k:(pos[k],k))

    @lru_cache(None)
    def partition(i):
        if i==len(ordered):
            return 0,0.,()
        best=None
        count=0
        for j in range(i,len(ordered)):
            k=ordered[j]
            count+=len(by_pole[k])
            if count>GROUP_LIMIT:
                break
            run=ordered[i:j+1]
            cost,host=min((sum(abs(pos[k]-pos[h])*len(by_pole[k]) for k in run),h) for h in run)
            n,d,groups=partition(j+1)
            candidate=(n+1,d+cost,((host,tuple(run)),)+groups)
            if best is None or candidate<best:
                best=candidate
        if best is None:
            raise ValueError('A single pole exceeds the residential transformer group limit')
        return best

    return [(host,[m for k in run for m in by_pole[k]]) for host,run in partition(0)[2]]


def register_rows(town, primary, register):
    poles=indexed(primary,'distribution_pole')
    buildings=indexed(town,'residential_building')
    parcels=indexed(town,'residential_parcel')
    facilities=indexed(town,'facility')
    homes={f['properties']['home_id']:f for f in town if f['properties']['layer']=='home'}
    approaches={f['properties']['parcel_id']:xy(f['geometry']['coordinates'][0]) for f in town
                if f['properties']['layer']=='driveway_approach'}
    rings={k:list(map(xy,f['geometry']['coordinates'][0])) for k,f in buildings.items()}
    members=defaultdict(list)
    for row in register:
        cid=row['customer_id']
        if row['feeder_id']!='F2':
            continue
        meter=row['electric_meter_id']
        if not meter:
            raise ValueError(f'Missing F2 meter for {cid}')
        f=homes[cid] if cid in homes else facilities[cid]
        p=f['properties']
        branch=p['service_branch_id']
        local={k:xy(v['geometry']['coordinates']) for k,v in poles.items() if branch in v['properties']['branch_ids']}
        if cid in homes:
            if p['meter_id']!=meter:
                raise ValueError(f'{cid}: inconsistent meter identifier')
            wall=rings[p['building_id']]
            parcel=list(map(xy,parcels[p['parcel_id']]['geometry']['coordinates'][0]))
            obstacles=[r for r in rings.values() if math.dist(mean(r[:-1]),mean(wall[:-1]))<170]
            pole,route=residential_route(local,wall,parcel,approaches[p['parcel_id']],obstacles)
            height=round(min(4.0,.78*p['building_height_m']),2)
        else:
            match=[k for k in local if poles[k]['properties'].get('customer_id')==cid]
            if len(match)!=1:
                raise ValueError(f'{cid}: expected one primary terminal pole, got {match}')
            pole=match[0]
            a,b=map(xy,p['road_frontage_endpoints'])
            norm=math.dist(a,b)
            along=((b[0]-a[0])/norm,(b[1]-a[1])/norm)
            centre=xy(p['site_center'])
            # Set the metered pedestal back into the lot, off the driveway centreline.
            end=(centre[0]+7*along[1]+6*along[0],centre[1]-7*along[0]+6*along[1])
            if not point_inside(end,list(map(xy,f['geometry']['coordinates'][0]))):
                raise ValueError(f'{cid}: cabinet lies outside site')
            route=[local[pole],end]
            height=METER_HEIGHT
        members[branch].append(dict(customer=cid,meter=meter,anchor=pole,route=route,
            height=height,building=p.get('building_id',''),parcel=p.get('parcel_id',''),
            facility='' if cid in homes else cid))
    return members


def csv_text(rows):
    output=io.StringIO(newline='')
    writer=csv.DictWriter(output,fieldnames=list(rows[0]),lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def build_services(town,primary,register):
    """Return secondary features and 58 service records. Primary assets are inputs."""
    primary_kv = electrical_design()['feeder_nominal_kv_ll']['F2']
    pole_assets=indexed(primary,'distribution_pole')
    poles={k:xy(v['geometry']['coordinates']) for k,v in pole_assets.items()}
    hv_spans=indexed(primary,'primary_span')
    source_node_id=hv_spans['F2-SPAN-MAIN-001']['properties']['from_node_id']
    parent=tree_paths(hv_spans.values(),source_node_id)
    routes=indexed(town,'schematic_feeder')
    members=register_rows(town,primary,register)
    assets=[]
    records=[]
    for branch,customers in sorted(members.items()):
        street=list(map(xy,routes[branch]['geometry']['coordinates']))
        direct_site=bool(customers[0]['facility'])
        groups=([(customers[0]['anchor'],customers)] if direct_site else
                residential_groups(customers,poles,street))
        if direct_site and len(customers)!=1:
            raise ValueError(f'{branch}: separate transformer required for each facility')
        for i,(host,group) in enumerate(groups,1):
            tx=f'F2-TX-{branch[3:]}-{i:02}'
            tx_pos=poles[host]
            mounted_at=round(min(7.7,pole_assets[host]['properties']['attachment_height_agl_m']-.8),2)
            assets.append(feature('distribution_transformer',tx,'Point',lonlat(tx_pos),
                primary_circuit_nominal_kv_ll=primary_kv,
                branch_id=branch,from_node_id=host,to_node_id=tx,mounted_on_pole_id=host,
                mounting='pole',height_agl_m=mounted_at,secondary_attachment_agl_m=LV_HEIGHT,
                customer_ids=sorted(m['customer'] for m in group)))
            # Parallel secondary spans use existing primary supports along this street.
            branch_spans=[s for s in hv_spans.values() if s['properties']['branch_id']==branch]
            local_parent=tree_paths(branch_spans,host)
            anchors={m['anchor'] for m in group}
            used={host}
            lv_node={host:tx}
            lv_paths={host:[]}
            for anchor in sorted(anchors):
                path=[]
                p=anchor
                while p not in used:
                    path.append(p)
                    p=local_parent[p][0]
                for q in reversed(path):
                    prev,edge=local_parent[q]
                    lv_node[q]=f'{tx}-LV-{q}'
                    node=lv_node[q]
                    # A phase conductor and a secondary attachment on one pole are separate nodes.
                    assets.append(feature('secondary_junction',node,'Point',lonlat(poles[q]),
                        transformer_id=tx,branch_id=branch,mounted_on_pole_id=q,height_agl_m=LV_HEIGHT))
                    seg=f'{tx}-SEC-{q}'
                    hv=hv_spans[edge]
                    coords=hv['geometry']['coordinates']
                    if prev!=hv['properties']['from_node_id']:
                        coords=coords[::-1]
                    assets.append(feature('secondary_span',seg,'LineString',coords,
                        from_node_id=lv_node[prev],to_node_id=node,branch_id=branch,
                        transformer_id=tx,from_support_id=prev,to_support_id=q,
                        from_attachment_height_agl_m=LV_HEIGHT,to_attachment_height_agl_m=LV_HEIGHT,installation='overhead',
                        length_m=round(path_length(list(map(xy,coords))),2),primary_span_id=edge))
                    lv_paths[q]=lv_paths[prev]+[seg]
                    used.add(q)
            for m in sorted(group,key=lambda d:d['customer']):
                anchor=m['anchor']
                cid=m['customer']
                short=cid.removeprefix('SYN-')
                p=lv_node[anchor]
                physical=anchor
                route=m['route']
                secondary=lv_paths[anchor].copy()
                overhead=not bool(m['facility'])
                supports=[route[0]]
                for a,b in zip(route,route[1:]):
                    sections=math.ceil(math.dist(a,b)/MAX_DROP) if overhead else 1
                    supports.extend(interp(a,b,j/sections) for j in range(1,sections+1))
                for j,coord in enumerate(supports[1:-1],1):
                    pid=f'F2-LVP-{short}-{j:02}'
                    assets.append(feature('service_pole',pid,'Point',lonlat(coord),branch_id=branch,
                        transformer_id=tx,customer_id=cid,height_agl_m=8.2,attachment_height_agl_m=LV_HEIGHT))
                    sid=f'F2-LVS-{short}-{j:02}'
                    assets.append(feature('secondary_span',sid,'LineString',
                        [lonlat(supports[j-1]),lonlat(coord)],transformer_id=tx,branch_id=branch,
                        from_node_id=p,to_node_id=pid,from_support_id=physical,to_support_id=pid,
                        installation='overhead',from_attachment_height_agl_m=LV_HEIGHT,to_attachment_height_agl_m=LV_HEIGHT,
                        length_m=round(math.dist(supports[j-1],coord),2)))
                    p,physical=pid,pid
                    secondary.append(sid)
                drop,terminal=f'F2-DROP-{short}',f'F2-SP-{short}'
                common=dict(branch_id=branch,customer_id=cid,meter_id=m['meter'],transformer_id=tx)
                length=round(math.dist(supports[-2],supports[-1]),2)
                extra={} if overhead else {'burial_depth_m':.8,'transition':'Pole riser to buried cable and cabinet riser'}
                assets.append(feature('service_drop',drop,'LineString',list(map(lonlat,supports[-2:])),
                    from_node_id=p,to_node_id=terminal,from_support_id=physical,**common,
                    installation='overhead' if overhead else 'underground',length_m=length,
                    from_attachment_height_agl_m=LV_HEIGHT,to_attachment_height_agl_m=m['height'],**extra))
                assets.append(feature('service_point',terminal,'Point',lonlat(supports[-1]),**common,
                    service_drop_id=drop,attachment_height_agl_m=m['height'],meter_height_agl_m=METER_HEIGHT,
                    terminal_type='building wall attachment' if overhead else 'site meter cabinet',
                    building_id=m['building'],parcel_id=m['parcel'],facility_id=m['facility']))
                hv_ids=upstream_path(parent,host)
                # Ordered paths are packed as pipe-separated IDs so CSV stays relational and readable.
                hv_routes=list(dict.fromkeys(hv_spans[k]['properties']['branch_id'] for k in hv_ids))
                records.append(dict(customer_id=cid,meter_id=m['meter'],building_id=m['building'],
                    parcel_id=m['parcel'],facility_id=m['facility'],feeder_id='F2',branch_id=branch,
                    source_node_id=source_node_id,primary_route_ids='|'.join(hv_routes),primary_span_ids='|'.join(hv_ids),
                    transformer_id=tx,transformer_pole_id=host,secondary_span_ids='|'.join(secondary),
                    service_pole_id=physical,service_drop_id=drop,service_point_id=terminal,substation_id=STATION))
    records.sort(key=lambda r:r['customer_id'])
    return assets,records


def validate_paths(assets, rows, source_position):
    """Verify that every customer service can be traced through its named physical edges."""
    index = {item['properties']['id']: item for item in assets}
    if len(index) != len(assets):
        raise ValueError('Asset IDs must be unique')
    if len(rows) != 58 or len({r['customer_id'] for r in rows}) != len(rows):
        raise ValueError('F2 requires distinct connections for all 58 customers')
    if len({r['meter_id'] for r in rows}) != len(rows):
        raise ValueError('Meter IDs must be unique')
    for row in rows:
        node = row['source_node_id']
        position = source_position
        spans = row['primary_span_ids'].split('|') + [row['transformer_id']]
        if row['secondary_span_ids']:
            spans.extend(row['secondary_span_ids'].split('|'))
        spans.append(row['service_drop_id'])
        for ident in spans:
            segment = index[ident]
            props = segment['properties']
            coords = segment['geometry']['coordinates']
            first, last = (coords, coords) if segment['geometry']['type'] == 'Point' else (coords[0], coords[-1])
            if props['from_node_id'] != node or first != position:
                raise ValueError(f"{row['customer_id']}: disconnected {ident}")
            position, node = last, props['to_node_id']
        if node != row['service_point_id'] or index[node]['geometry']['coordinates'] != position:
            raise ValueError(f"{row['customer_id']}: invalid terminal")
        if index[node]['properties']['meter_id'] != row['meter_id']:
            raise ValueError(f"{row['customer_id']}: meter mismatch")


def main(topology_only=False):
    town=json.loads(MAP.read_text())['features']
    with REGISTER.open(newline='') as file:
        register=list(csv.DictReader(file))
    primary=build_primary(town)
    secondary,connections=build_services(town,primary,register)
    all_assets=[*primary,*secondary]
    apply_service_ratings('F2', all_assets, connections)
    centre = indexed(town, 'facility')[STATION]['properties']['station_center']
    takeoff = station_interfaces(centre)['F2']
    validate_paths(all_assets, connections, takeoff['coordinates'])
    counts = dict(Counter(f['properties']['layer'] for f in all_assets))
    collection = {
        'type': 'FeatureCollection',
        'name': 'West Hydro F2 distribution network',
        'description': 'Synthetic F2 assets from station takeoff to customer termination.',
        'substation_id': STATION, 'source_node_id': takeoff['id'],
        'primary_nominal_kv_ll': takeoff['nominal_kv_ll'], 'sizing_record': SIZING.name,
        'service_transformer_sizing_record': SCHEDULE.name,
        'source_node': {**takeoff, 'description': 'Outgoing F2 line terminal at the West Hydro substation'},
        'asset_counts': counts,
        'design_assumptions': {
            'coordinate_system': 'WGS84 longitude, latitude. Lengths are horizontal metres on the township map grid. Named heights are metres above local ground.',
            'residential_grouping': f'Group nearby homes sharing the same local primary branch, up to {GROUP_LIMIT} services per transformer. Keep services using the same takeoff pole together.',
            'secondary': 'Shared secondary spans are attached below primary lines on their existing supports. Longer house connections use additional secondary-only poles inside the served parcel.',
            'overhead_service': f'House connections land on the building face. Maximum design drop length {MAX_DROP:g} m. Low-voltage wire attachments at poles are {LV_HEIGHT:g} m above ground. Building attachment heights are 78% of roof-peak height, capped at 4 m.',
            'commercial_service': 'One three-phase pole-mounted bank and one buried secondary service per site. The single map symbol represents the aggregate bank. Cables descend the pole and rise to independent meter cabinets. Scenario burial depth 0.8 m.',
            'meters': 'Meter height is 1.5 m above local ground. A house service point records the wall attachment and the meter at that plan location.',
            'scope': 'The service-transformer schedule supplies nameplates, secondary voltages and winding configurations. The conductor study assigns the phase connections of residential transformers. Terrain and wire sag remain open inputs.',
        },
        'features': all_assets,
    }
    if not topology_only:
        apply_conductor_study(collection, connections)
        apply_feeder_flow(collection, connections)
    NETWORK.write_text(json.dumps(collection, ensure_ascii=False, indent=2) + '\n')
    CONNECTIONS.write_text(csv_text(connections))
    print(counts)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--topology-only', action='store_true',
                        help='build fresh geometry and service paths before running the conductor study')
    main(parser.parse_args().topology_only)
