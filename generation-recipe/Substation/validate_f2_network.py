"""Validate the published Draft 03 F2 network and its two customer registers.

Run with python3 Substation/validate_f2_network.py from any directory. The checks
read the release files independently of both builders and never modify them.
"""

import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from validate_service_ratings import check_service_voltages
from validate_conductor_results import check_conductor_results

SUB = Path(__file__).resolve().parent
MAP = SUB.parent / "Maps" / "Draft 03"
STATION = "SYN-SUB01"
SOURCE = "SUB01-F2-OUT"
BRANCH_CUSTOMERS = {"F2-PJ": 14, "F2-PJ-A": 6, "F2-SN": 16, "F2-SH": 12,
                    "F2-SH-A": 8, "F2-EV": 1, "F2-GAS": 1}
LAYERS = {"distribution_pole", "primary_span", "distribution_transformer",
          "secondary_junction", "secondary_span", "service_pole", "service_drop",
          "service_point"}
LINE_LAYERS = {"primary_span", "secondary_span", "service_drop"}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs, what):
    result = {}
    for key, value in pairs:
        check(key and key not in result, f"Missing or duplicate {what}: {key}")
        result[key] = value
    return result


def props(feature):
    return feature["properties"]


def coords(feature):
    return feature["geometry"]["coordinates"]


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source))


def xy(point):
    return ((point[0]+117.54)*111320*math.cos(math.radians(49.438)),
            (point[1]-49.438)*111220)


def boundary_distance(point, ring):
    q = xy(point)
    nearest = math.inf
    for p, r in zip(ring, ring[1:]):
        a, b = xy(p), xy(r)
        x, y = b[0]-a[0], b[1]-a[1]
        squared = x*x+y*y
        t = max(0, min(1, ((q[0]-a[0])*x+(q[1]-a[1])*y)/squared)) if squared else 0
        nearest = min(nearest, math.dist(q, (a[0]+x*t, a[1]+y*t)))
    return nearest


def inside(point, ring):
    x, y = point
    return sum((a[1] > y) != (b[1] > y) and
               a[0]+(y-a[1])*(b[0]-a[0])/(b[1]-a[1]) > x
               for a, b in zip(ring, ring[1:])) % 2 == 1


def intersection(a, b, c, d):
    dx, dy = b[0]-a[0], b[1]-a[1]
    vx, vy = d[0]-c[0], d[1]-c[1]
    det = dx*vy-dy*vx
    if abs(det) <= 1e-18:
        return None
    rx, ry = c[0]-a[0], c[1]-a[1]
    t, u = (rx*vy-ry*vx)/det, (rx*dy-ry*dx)/det
    if 0 <= t <= 1 and 0 <= u <= 1:
        return (round(a[0]+t*dx, 8), round(a[1]+t*dy, 8))
    return None


def validate_takeoff(base, network, feeder, source_id):
    """Check a feeder's external source port against the station terminal and its first span."""
    station = base[STATION]
    source = network["source_node"]
    check(network["source_node_id"] == source["id"] == source_id and network["substation_id"] == STATION,
          f"{feeder}: wrong outgoing terminal or substation")
    terminal = base[source_id]
    point = coords(terminal)
    check(source["coordinates"] == point and inside(point, coords(station)[0]) and
          coords(base[feeder])[0] == props(station)["station_center"],
          f"{feeder}: physical source or planning guide differs from the yard")
    head = base[source["external_asset_id"]]
    check(props(head)["layer"] == "primary_span" and props(head)["feeder_id"] == feeder and
          props(head)["from_node_id"] == source_id and coords(head)[0] == point and
          props(head)["from_attachment_height_agl_m"] == source["attachment_height_agl_m"] ==
          props(terminal)["attachment_height_agl_m"],
          f"{feeder}: first span does not meet the correct yard terminal in 3D")
    return point


def validate(town, network, feeder_rows, connection_rows, placement_rows):
    check(town["type"] == network["type"] == "FeatureCollection", "Invalid GeoJSON collection")
    check_service_voltages(network, connection_rows, "F2")
    check_conductor_results(network, connection_rows, "F2")
    net = unique(((props(f)["id"], f) for f in network["features"]), "network ID")
    base = unique(((props(f)["id"], f) for f in town["features"] if props(f).get("id")),
                  "township asset ID")
    embedded = {i: f for i, f in base.items()
                if props(f)["layer"] in LAYERS and props(f).get("feeder_id") == "F2"}
    check(embedded.keys() == net.keys(), "Township and standalone F2 feature IDs differ")
    check(all(embedded[i] == f for i, f in net.items()), "Embedded F2 asset content differs")
    home = unique(((props(f)["home_id"], props(f)) for f in town["features"]
                   if props(f)["layer"] == "home"), "township home ID")
    placement = unique(((r["home_id"], r) for r in placement_rows), "home placement ID")
    registry = unique(((r["customer_id"], r) for r in feeder_rows), "customer registration")
    customers = unique(((r["customer_id"], r) for r in connection_rows), "service record")
    expected_homes = {f"SYN-H{n:02d}" for n in range(1, 57)}
    expected = expected_homes | {"SYN-EV01", "SYN-GAS01"}
    check(set(home) == set(placement) == expected_homes, "Home inventory is incomplete")
    check(set(customers) == expected, "Missing or unexpected F2 customers")
    check(set(registry) == expected | {"SYN-MILL01"}, "Feeder register coverage differs")
    for cid, r in registry.items():
        check(r["substation_id"] == STATION and
              r["feeder_id"] == ("F1" if cid == "SYN-MILL01" else "F2"),
              f"{cid}: wrong source or feeder registration")
    unique(((r["meter_id"], c) for c, r in customers.items()), "customer meter")
    tally = Counter(r["branch_id"] for r in customers.values())
    check(tally == BRANCH_CUSTOMERS, f"Customer counts by branch differ: {dict(tally)}")
    check(base["F1"]["properties"]["serves"] == ["SYN-MILL01"] and
          base["SYN-MILL01"]["properties"]["pump_electricity_feeder_id"] == "F1",
          "F1 must serve the mill and its intake pump")
    groups = defaultdict(list)
    node = {SOURCE: validate_takeoff(base, network, "F2", SOURCE)}
    for i, f in net.items():
        p = props(f)
        layer = p["layer"]
        check(layer in LAYERS and p["feeder_id"] == "F2", f"{i}: wrong layer or feeder")
        should_be_line = layer in LINE_LAYERS
        geom_type = "LineString" if should_be_line else "Point"
        check(f["geometry"]["type"] == geom_type, f"{i}: expected {geom_type}")
        points = coords(f) if should_be_line else [coords(f)]
        check(all(len(q) == 2 and all(isinstance(x, (int, float)) and math.isfinite(x) for x in q)
                  and -180 <= q[0] <= 180 and -90 <= q[1] <= 90 for q in points),
              f"{i}: invalid WGS84 coordinates")
        for field, value in p.items():
            if "height" in field and "agl" in field:
                check(isinstance(value, (int, float)) and math.isfinite(value) and value > 0,
                      f"{i}: invalid {field}")
        if should_be_line:
            metres = sum(math.dist(xy(a), xy(b)) for a, b in zip(points, points[1:]))
            check(metres > 0 and abs(p["length_m"]-metres) < .02, f"{i}: wrong plan length")
        else:
            node[i] = points[0]
        groups[layer].append(i)

    def require_layer(key, kind):
        check(key in net and props(net[key])["layer"] == kind, f"Expected {kind} at {key}")
        return props(net[key])

    def mount(symbol, mounted_id):
        pole = require_layer(mounted_id, "distribution_pole")
        check(node[symbol] == node[mounted_id], f"{symbol}: mounting coordinates differ")
        check(props(net[symbol])["height_agl_m"] < pole["height_agl_m"],
              f"{symbol}: mounting above pole")
        return pole

    for pole in groups["distribution_pole"] + groups["service_pole"]:
        p = props(net[pole])
        check(0 < p["attachment_height_agl_m"] <= p["height_agl_m"],
              f"{pole}: invalid attachment height")
    for i in groups["secondary_junction"]:
        p = props(net[i])
        mount(i, p["mounted_on_pole_id"])
        require_layer(p["transformer_id"], "distribution_transformer")
    for tx in groups["distribution_transformer"]:
        p = props(net[tx])
        pole = mount(tx, p["mounted_on_pole_id"])
        check(p["mounting"] == "pole" and p["from_node_id"] == p["mounted_on_pole_id"] and
              p["to_node_id"] == tx and p["branch_id"] in pole["branch_ids"] and
              0 < p["secondary_attachment_agl_m"] <= p["height_agl_m"],
              f"{tx}: invalid transformer connections")

    # Model a transformer as a directed edge from its physical support to its
    # electrically distinct LV node, even though the two plan coordinates coincide.
    incoming = {}
    child = defaultdict(list)
    for layer in sorted(LINE_LAYERS | {"distribution_transformer"}):
        for i in groups[layer]:
            p = props(net[i])
            a, b = p["from_node_id"], p["to_node_id"]
            check(a in node and b in node and b != SOURCE and b not in incoming,
                  f"{i}: absent node, duplicate incoming connection, or reverse source edge")
            incoming[b] = i
            child[a].append(b)
            if layer == "distribution_transformer":
                continue
            q = coords(net[i])
            check(q[0] == node[a] and q[-1] == node[b], f"{i}: disconnected endpoint geometry")
            if layer == "primary_span":
                check((a == SOURCE or p["branch_id"] in require_layer(a, "distribution_pole")["branch_ids"])
                      and p["branch_id"] in require_layer(b, "distribution_pole")["branch_ids"],
                      f"{i}: inconsistent primary branch membership")
                ha = props(base[a])["attachment_height_agl_m"]
                hb = props(net[b])["attachment_height_agl_m"]
                check((p["from_attachment_height_agl_m"], p["to_attachment_height_agl_m"]) == (ha, hb),
                      f"{i}: inconsistent primary attachment heights")
            else:
                def lv_height(n):
                    q = props(net[n])
                    return next(q[k] for k in ("secondary_attachment_agl_m", "attachment_height_agl_m",
                                               "height_agl_m") if k in q)
                check((p["from_attachment_height_agl_m"], p["to_attachment_height_agl_m"]) == (lv_height(a), lv_height(b)),
                      f"{i}: inconsistent LV attachment heights")
                check(p["from_support_id"] in node and node[p["from_support_id"]] == node[a],
                      f"{i}: invalid sending support")
                if layer == "secondary_span":
                    check(p["to_support_id"] in node and node[p["to_support_id"]] == node[b],
                          f"{i}: invalid receiving support")
    queue = [SOURCE]
    seen = set(queue)
    for a in queue:
        for b in child[a]:
            check(b not in seen, f"{b}: directed cycle or multiple supply paths")
            seen.add(b)
            queue.append(b)
    check(seen == set(node) and len(incoming) == len(node)-1, "F2 contains disconnected assets")
    check(len(child[SOURCE]) == 1 and props(net[incoming[child[SOURCE][0]]])["branch_id"] == "F2",
          "Only the F2 trunk may leave the station in the detailed network")
    guides = {i for i, f in base.items() if props(f)["layer"] == "schematic_feeder" and
              (i == "F2" or props(f).get("feeder_id") == "F2")}
    check({props(net[i])["branch_id"] for i in groups["primary_span"]} == guides,
          "Mapped F2 feeder route lacks a physical span or a span uses an unknown route")

    owned = defaultdict(list)
    for cid, rec in customers.items():
        reg = registry[cid]
        meter, end, drop, tx = (rec[k] for k in ["meter_id", "service_point_id",
                                                    "service_drop_id", "transformer_id"])
        e = require_layer(end, "service_point")
        dp = require_layer(drop, "service_drop")
        tp = require_layer(tx, "distribution_transformer")
        check(rec["source_node_id"] == SOURCE and rec["substation_id"] == STATION and rec["feeder_id"] == "F2" and
              meter == reg["electric_meter_id"] and e["meter_id"] == dp["meter_id"] == meter,
              f"{cid}: bad register or meter join")
        check(e["customer_id"] == dp["customer_id"] == cid and e["service_drop_id"] == drop
              and e["transformer_id"] == dp["transformer_id"] == tx
              and e["branch_id"] == dp["branch_id"] == tp["branch_id"] == rec["branch_id"]
              and rec["transformer_pole_id"] == tp["mounted_on_pole_id"]
              and rec["service_pole_id"] == dp["from_support_id"] and not child[end],
              f"{cid}: service assets do not join")
        for k in ["building_id", "parcel_id", "facility_id"]:
            check(rec[k] == e[k], f"{cid}: inconsistent {k}")
        if cid in home:
            h = home[cid]
            for k in ["building_id", "parcel_id", "meter_id", "feeder_id"]:
                check(h[k] == rec[k] == placement[cid][k], f"{cid}: mismatched {k} across inventories")
            hgeom = base[h["building_id"]]
            check(props(hgeom)["parcel_id"] == h["parcel_id"] and
                  boundary_distance(node[end], coords(hgeom)[0]) <= .02 and
                  inside(node[end], coords(base[h["parcel_id"]])[0]) and
                  e["attachment_height_agl_m"] <= props(hgeom)["building_height_m"],
                  f"{cid}: terminal is not on the correct building wall inside its parcel")
            check(dp["installation"] == "overhead" and e["meter_height_agl_m"] > 0,
                  f"{cid}: invalid residential service")
        else:
            check(e["facility_id"] == cid and props(base[cid])["feeder"] == "F2" and
                  props(base[cid])["service_branch_id"] == rec["branch_id"] and
                  inside(node[end], coords(base[cid])[0]) and dp["installation"] == "underground"
                  and dp["burial_depth_m"] > 0 and e["meter_height_agl_m"] > 0,
                  f"{cid}: invalid commercial cabinet or underground service")
        path = []
        cur = end
        while cur != SOURCE:
            edge = incoming[cur]
            path.append(edge)
            cur = props(net[edge])["from_node_id"]
        path.reverse()
        hv = [i for i in path if props(net[i])["layer"] == "primary_span"]
        lv = [i for i in path if props(net[i])["layer"] == "secondary_span"]
        branches = list(dict.fromkeys(props(net[i])["branch_id"] for i in hv))
        check(path == [*hv, tx, *lv, drop] and rec["primary_span_ids"] == "|".join(hv) and
              rec["secondary_span_ids"] == "|".join(lv) and rec["primary_route_ids"] == "|".join(branches),
              f"{cid}: chronological CSV path differs from the traced electrical graph")
        owned[tx].append(cid)
    check(len(groups["service_drop"]) == len(groups["service_point"]) == len(customers),
          "Extra/missing customer service geometry")
    for tx in groups["distribution_transformer"]:
        assigned = props(net[tx])["customer_ids"]
        check(sorted(assigned) == sorted(owned[tx]) and assigned, f"{tx}: wrong customer membership")

    # Every overhead conductor is checked against the source shoreline segments.
    crossing = "F2-CEDAR-X01"
    candidates = [i for i in groups["primary_span"] if props(net[i]).get("river_crossing_id") == crossing]
    check(len(candidates) == 1 and coords(net[candidates[0]]) == coords(base[crossing]),
          "Cedar crossing disagrees with mapped support endpoints")
    rivers = {i: coords(f) for i, f in base.items() if props(f)["layer"] == "public_river_shoreline"}
    check({"CEDAR-RIVER", "SILVERWATER-RIVER"} <= rivers.keys(), "Missing river shorelines")
    for layer in LINE_LAYERS:
        for i in groups[layer]:
            s = coords(net[i])
            for rid, pieces in rivers.items():
                hits = {p for a, b in zip(s, s[1:]) for piece in pieces for c, d in zip(piece, piece[1:])
                        if (p := intersection(a, b, c, d)) is not None}
                check(len(hits) == (2 if i == candidates[0] and rid == "CEDAR-RIVER" else 0),
                      f"{i}: unexpected crossing count for {rid}")
    return {**{layer: len(groups[layer]) for layer in sorted(groups)}, "branches": len(guides),
            "customers": len(customers), "meters": len({r["meter_id"] for r in customers.values()}),
            "total_features": len(net)}


def main():
    town = json.loads((MAP / "Synthoria Draft 03.geojson").read_text())
    network = json.loads((SUB / "F2 distribution network.geojson").read_text())
    result = validate(town, network, rows(SUB / "feeder-customers.csv"),
                      rows(SUB / "F2 service connections.csv"), rows(MAP / "Synthoria Home Placement.csv"))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
