"""Build the fictional West Hydro F2 primary plant from the current township GeoJSON.

The existing feeder features are routing guides. This builder retains electrical tees,
the station head and both mapped supports for the synthetic Cedar River crossing. On the
five residential streets, it puts poles in a six-metre verge and tests positions against
driveways, buildings, parcels and mapped roads. Other branches already have roadside
offsets or cross open land. Shared tees receive one support and a list of branch IDs.

The spacing targets and above-ground heights below are simulation parameters. Longer
spans suit the open corridor and higher dedicated supports mark the river crossing.
Every coordinate is WGS84 longitude/latitude. A 3-D renderer must add the local terrain
elevation to the recorded AGL attachment height. Span lengths are horizontal distances.
"""

import math
from collections import defaultdict
from build_station_yard import STATION, station_interfaces

ORIGIN = (-117.54, 49.438)
LON_M = 111_320 * math.cos(math.radians(ORIGIN[1]))
LAT_M = 111_220

# dx, dy in metres, east and north. The shorter streets run E-W except Alderbank.
STREET_VERGES = {
    "F2-PJ": (0, 6), "F2-PJ-A": (0, 6),
    "F2-SH": (0, 6), "F2-SH-A": (0, 6), "F2-SN": (6, 0),
    "F2-PJ-COURT": (6, 0), "F2-SH-COURT": (-6, 0),
}
# Put intersection poles clear of BOTH road axes. These shared positions apply
# to the access feeder as well as to every local branch that starts at the tee.
INTERSECTION_OFFSETS = {
    "F2-PJ": (6, 6), "F2-PJ-A": (6, 6), "F2-SH": (-6, 6),
    "F2-SH-A": (-6, 6), "F2-SN": (6, 6),
}
COMMERCIAL_SITES = {"F2-GAS": "SYN-GAS01", "F2-EV": "SYN-EV01"}
OPEN_ROUTES = {"F2", "F2-SOUTH"}
CROSSING = "F2-CEDAR-X01"


def _xy(point):
    return ((point[0] - ORIGIN[0]) * LON_M, (point[1] - ORIGIN[1]) * LAT_M)


def _ll(point):
    return [round(ORIGIN[0] + point[0] / LON_M, 8),
            round(ORIGIN[1] + point[1] / LAT_M, 8)]


def _mix(a, b, t):
    return (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))


def _line_distance(p, a, b):
    x, y = b[0] - a[0], b[1] - a[1]
    dd = x*x + y*y
    t = min(1, max(0, ((p[0] - a[0])*x + (p[1] - a[1])*y) / dd)) if dd else 0
    return math.dist(p, (a[0] + t*x, a[1] + t*y))


def _bounds(points):
    return (min(p[0] for p in points), min(p[1] for p in points),
            max(p[0] for p in points), max(p[1] for p in points))


def _ray_crossings(p, segments):
    """Horizontal ray to west. Works for parcel rings and the atlas shoreline pieces."""
    return sum((a[1] > p[1]) != (b[1] > p[1]) and
               a[0] + (p[1]-a[1]) * (b[0]-a[0]) / (b[1]-a[1]) < p[0]
               for a, b in segments)


class _Siting:
    def __init__(self, features):
        self.land_checks = []
        self.banks = defaultdict(list)
        road_margins = {"public_road": 4.5, "residential_access": 3.5,
                        "proposed_street": 3.5, "driveway_approach": 3.0,
                        "facility_driveway": 3.0, "freight_access": 3.0}
        for f in features:
            layer = f["properties"].get("layer")
            coords = f["geometry"]["coordinates"]
            if layer == "public_river_shoreline":
                for line in coords:
                    p = [_xy(c) for c in line]
                    self.banks[f["properties"]["id"]].extend(zip(p, p[1:]))
            elif layer in road_margins:
                p = [_xy(c) for c in coords]
                margin = road_margins[layer]
                self.land_checks.append((_bounds(p), list(zip(p, p[1:])), margin, False))
            elif layer in {"residential_parcel", "residential_building"}:
                p = [_xy(c) for c in coords[0]]
                margin = 1.0 if layer == "residential_building" else 0.1
                self.land_checks.append((_bounds(p), list(zip(p, p[1:])), margin, True))

    def clear(self, point):
        x, y = point
        for (x0, y0, x1, y1), segs, margin, closed in self.land_checks:
            if not (x0-margin <= x <= x1+margin and y0-margin <= y <= y1+margin):
                continue
            if closed and _ray_crossings(point, segs) % 2:
                return False
            if any(_line_distance(point, a, b) < margin for a, b in segs):
                return False
        return not any(_ray_crossings(point, segs) % 2 for segs in self.banks.values())


def _bend_indices(points, tolerance=1.25):
    """Find the visible turns; input road-junction and driveway vertices may be collinear."""
    if len(points) < 3:
        return [0, len(points)-1]
    err, idx = max((_line_distance(p, points[0], points[-1]), i)
                   for i, p in enumerate(points[1:-1], 1))
    if err <= tolerance:
        return [0, len(points)-1]
    return _bend_indices(points[:idx+1], tolerance)[:-1] + [
        idx+i for i in _bend_indices(points[idx:], tolerance)]


def _feature(kind, coords, layer, asset_id, **properties):
    return {"type": "Feature", "geometry": {"type": kind, "coordinates": coords},
            "properties": {"layer": layer, "id": asset_id, "feeder_id": "F2",
                           "geometry_basis": "Synthetic schematic", **properties}}


def build_primary(township_features):
    """Return pole Points and span LineStrings, or fail if the source routes cannot join."""
    features = list(township_features)
    assets = {f["properties"]["id"]: f for f in features if "id" in f["properties"]}
    routes = {i: f for i, f in assets.items()
              if f["properties"]["layer"] == "schematic_feeder" and
              (i == "F2" or f["properties"].get("feeder_id") == "F2")}
    parent = {i: f["properties"].get("parent_id") for i, f in routes.items()}
    if {i for i, p in parent.items() if p is None} != {"F2"}:
        raise ValueError("F2 must be the only route leaving the substation")
    source = {i: [tuple(p) for p in f["geometry"]["coordinates"]] for i, f in routes.items()}
    shared_offsets = {source[i][0]: off for i, off in INTERSECTION_OFFSETS.items()}
    crossing_keys = [tuple(p) for p in assets[CROSSING]["geometry"]["coordinates"]]
    split_id = "F2-RIVERSIDE-J01"
    split = tuple(assets[split_id]["geometry"]["coordinates"])
    children_at = defaultdict(set)
    for route, par in parent.items():
        if par is not None:
            start = source[route][0]
            if start not in source[par]:
                raise ValueError(f"{route} does not start on {par}")
            children_at[start].add(route)

    siting = _Siting(features)
    poles, spans = {}, []
    centre = assets[STATION]["properties"]["station_center"]
    takeoff = station_interfaces(centre)["F2"]
    head = takeoff["id"]
    anchor_nodes = {source["F2"][0]: head}
    if (routes["F2"]["properties"].get("source_station_id") != STATION or
            source["F2"][0] != tuple(centre)):
        raise ValueError("The F2 route guide must start at the station centre")
    # Keep downstream supports in their original positions on the route guide.
    # Only the physical takeoff of the first span moves with the station yard.
    positions = {head: takeoff["coordinates"]}
    attachments = {head: takeoff["attachment_height_agl_m"]}

    def route_points(route):
        points = []
        for key in source[route]:
            x, y = _xy(key)
            dx, dy = shared_offsets.get(key, STREET_VERGES.get(route, (0, 0)))
            points.append((x + dx, y + dy))
        if route in COMMERCIAL_SITES:
            # Stop the primary twelve metres before the customer, leaving space for
            # the customer connection even when the guide ends at the service point.
            a, b = points[-2:]
            points[-1] = _mix(b, a, min(0.45, 12 / math.dist(a, b)))
        return points

    def build_route(route):
        keys, points = source[route], route_points(route)
        end = len(keys)-1
        mandatory = sorted({0, end, *[i for i, k in enumerate(keys) if
                                       k in children_at or k in crossing_keys]})
        planned = [(points[0], keys[0], "junction")]
        for left, right in zip(mandatory, mandatory[1:]):
            water_span = [keys[left], keys[right]] == crossing_keys
            bends = [left+i for i in _bend_indices(points[left:right+1])]
            # A short road kink close to a compulsory junction can be carried by
            # that pole. The small lateral deviation is represented by a straight wire.
            controls = [left]
            for i in bends[1:-1]:
                if min(math.dist(points[i], points[controls[-1]]),
                       math.dist(points[i], points[right])) >= 16:
                    controls.append(i)
            controls.append(right)
            for first, last in zip(controls, controls[1:]):
                a, b = points[first], points[last]
                length = math.dist(a, b)
                spacing = 52 if route in OPEN_ROUTES else 40
                count = 1 if water_span else max(1, int(length/spacing + .5))
                for n in range(1, count+1):
                    forced = n == count and last in mandatory
                    key = keys[last] if forced else None
                    role = ("river support" if key in crossing_keys else
                            "junction" if key in children_at else
                            "terminal" if key == keys[-1] else
                            "angle" if n == count else "line")
                    p = _mix(a, b, n / count)
                    if not siting.clear(p):
                        if forced:
                            raise ValueError(f"Obstructed mandatory support on {route} at {_ll(p)}")
                        # Keep the support along its alignment and off an apron. At
                        # bends, search the incoming leg before the vertex.
                        step = (1, -1) if n < count else (-1,)
                        alternatives = (_mix(a, b, n/count + sign*shift/length)
                                        for shift in [1, 2, 3.5, 5, 7.5, 10, 12]
                                        for sign in step if shift < .35*length/count)
                        p = next((candidate for candidate in alternatives if siting.clear(candidate)), None)
                        if p is None:
                            raise ValueError(f"No clear support on {route} near {_ll(_mix(a,b,n/count))}")
                    planned.append((p, key, role))

        prefix = route.removeprefix("F2-")
        if prefix == "F2":
            prefix = "MAIN"
        last_node = None
        for index, (p, key, role) in enumerate(planned):
            if key is not None and key in anchor_nodes:
                node = anchor_nodes[key]
                if node != head:
                    memberships = poles[node]["properties"]["branch_ids"]
                    if route not in memberships:
                        memberships.append(route)
            else:
                node = f"F2-POLE-{prefix}-{index:03d}"
                ht = 15.0 if role == "river support" else 12.5 if route in OPEN_ROUTES else 11.0
                attachment = ht-1.5
                meta = dict(branch_ids=[route], support_role=role, height_agl_m=ht,
                            attachment_height_agl_m=attachment, primary_nominal_kv_ll=takeoff['nominal_kv_ll'])
                if key in crossing_keys:
                    meta["river_crossing_id"] = CROSSING
                if key == split:
                    meta["junction_id"] = split_id
                if key is not None and route in COMMERCIAL_SITES and key == keys[-1]:
                    meta["customer_id"] = COMMERCIAL_SITES[route]
                poles[node] = _feature("Point", _ll(p), "distribution_pole", node, **meta)
                positions[node] = poles[node]["geometry"]["coordinates"]
                attachments[node] = attachment
                if key is not None:
                    anchor_nodes[key] = node
            if last_node is not None:
                coords = [positions[last_node], positions[node]]
                length = math.dist(*[_xy(p) for p in coords])
                if length <= 0:
                    raise ValueError(f"Zero-length span on {route}")
                details = dict(branch_id=route, from_node_id=last_node, to_node_id=node,
                               nominal_kv_ll=takeoff['nominal_kv_ll'],
                               length_m=round(length, 2),
                               from_attachment_height_agl_m=attachments[last_node],
                               to_attachment_height_agl_m=attachments[node])
                if key == crossing_keys[1] and last_node == anchor_nodes.get(crossing_keys[0]):
                    details["river_crossing_id"] = CROSSING
                spans.append(_feature("LineString", coords, "primary_span",
                                      f"F2-SPAN-{prefix}-{index:03d}", **details))
            last_node = node

    completed = set()
    while len(completed) < len(routes):
        ready = sorted(i for i in routes if i not in completed and
                       (parent[i] is None or parent[i] in completed))
        if not ready:
            raise ValueError("The F2 branch hierarchy contains a cycle or a missing parent")
        for route in ready:
            build_route(route)
            completed.add(route)
    for f in poles.values():
        f["properties"]["branch_ids"].sort()
    return [*poles.values(), *spans]
