#!/usr/bin/env python3
"""Validate the saved release independently of the generator.

Only Python's standard library is required. Workbook XML is read directly;
the generator and its calendar helpers are deliberately not imported.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zipfile import ZipFile
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo


NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
TZ = ZoneInfo("America/Vancouver")
UTC = timezone.utc
ROOT = Path(__file__).resolve().parents[1]


def workbook_calendar(path):
    """Read roster/holiday rows without using the generator's implementation."""
    with ZipFile(path) as archive:
        strings = ["".join(n.itertext()) for n in ET.fromstring(
            archive.read("xl/sharedStrings.xml")).findall("m:si", NS)]
        sheets = ET.fromstring(archive.read("xl/workbook.xml")).find("m:sheets", NS)
        rels = {n.get("Id"): n.get("Target") for n in ET.fromstring(
            archive.read("xl/_rels/workbook.xml.rels"))}
        parsed = {}
        for sheet in sheets:
            if sheet.get("name") not in ("School Calendar", "Adult Occupations"):
                continue
            rel = sheet.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
            target = rels[rel]
            target = target.lstrip("/") if target.startswith("/") else "xl/" + target
            rows = []
            for row in ET.fromstring(archive.read(target)).findall(".//m:row", NS):
                values = {}
                for cell in row:
                    v = cell.find("m:v", NS)
                    value = "" if v is None else v.text
                    if cell.get("t") == "s":
                        value = strings[int(value)]
                    elif cell.get("t") == "inlineStr":
                        value = "".join(cell.itertext())
                    column = "".join(c for c in cell.get("r") if c.isalpha())
                    values[column] = value
                rows.append(values)
            parsed[sheet.get("name")] = rows
    holidays = set()
    for row in parsed["School Calendar"]:
        if row.get("D") == "Observed holiday":
            first = (datetime(1899, 12, 30) + timedelta(days=float(row["B"]))).date()
            last = (datetime(1899, 12, 30) + timedelta(days=float(row["C"]))).date()
            holidays.update(first + timedelta(days=n) for n in range((last-first).days + 1))
    roster = [r for r in parsed["Adult Occupations"] if r.get("G") == "Faux Mill"]
    return holidays, roster


def pick(headers, *candidates):
    for candidate in candidates:
        if candidate in headers:
            return candidate
    raise ValueError("Missing required column; expected one of " + repr(candidates))


def open_csv(path):
    return gzip.open(path, "rt", newline="", encoding="utf-8") if str(path).endswith(".gz") else path.open(newline="", encoding="utf-8")


def validate(minute_path, quarter_path, head, efficiency):
    holidays, roster = workbook_calendar(ROOT.parent / "Design/Synthoria Home Inputs.xlsx")
    violations = Counter()
    checks = {}
    annual = defaultdict(lambda: {"minutes": 0, "energy_kwh": 0.0, "river_l": 0.0, "components_kwh": defaultdict(float), "peak_1min_kw": 0.0})
    days = Counter()
    quarter_means = []
    half_means = []
    quarter_components = []
    quarter_starts = []
    q_sum = defaultdict(float)
    h_sum = 0.0
    max_component_error = max_pump_error = max_meter_error = 0.0
    max_15_error = 0.0
    count = 0
    start = datetime(2015, 1, 1, tzinfo=TZ).astimezone(UTC)
    stop = datetime(2018, 1, 1, tzinfo=TZ).astimezone(UTC)
    previous_meter = 0.0
    first_timestamp = last_timestamp = None
    with open_csv(minute_path) as handle:
        reader = csv.DictReader(handle)
        headers = reader.fieldnames
        utc_col = pick(headers, "interval_start_utc", "timestamp_utc")
        local_col = pick(headers, "interval_start_local", "timestamp_local")
        total_col = pick(headers, "total_kw", "site_total_kw", "mill_total_kw", "site_kw")
        pump_col = pick(headers, "river_pump_kw", "mill_pump_kw")
        litres_col = pick(headers, "river_l", "mill_river_l", "river_withdrawal_l")
        meter_col = pick(headers, "river_meter_m3", "mill_meter_m3", "river_meter_end_m3")
        components = [c for c in headers if c.endswith("_kw") and c != total_col]
        saw_col = pick(headers, "saw_line_kw", "saw_kw", "sawing_kw")
        planer_col = pick(headers, "planer_kw", "planing_kw")
        for row in reader:
            expected = start + timedelta(minutes=count)
            instant = datetime.fromisoformat(row[utc_col].replace("Z", "+00:00"))
            local = datetime.fromisoformat(row[local_col])
            true_local = expected.astimezone(TZ)
            if instant.utcoffset() != timedelta(0) or instant != expected:
                violations["utc_continuity_or_offset"] += 1
            if local != expected or local.isoformat() != true_local.isoformat():
                violations["local_offset_or_instant"] += 1
            if count == 0:
                first_timestamp = row[utc_col]
            last_timestamp = row[utc_col]
            numeric = {c: float(row[c]) for c in components + [total_col, litres_col, meter_col]}
            for c, value in numeric.items():
                if not math.isfinite(value) or value < 0:
                    violations["nonfinite_or_negative_" + c] += 1
            total = numeric[total_col]
            component_error = abs(math.fsum(numeric[c] for c in components)-total)
            max_component_error = max(max_component_error, component_error)
            if component_error > 1e-5:
                violations["component_sum"] += 1
            pump_error = abs(numeric[pump_col] - numeric[litres_col]*9.80665*head/(60000*efficiency))
            max_pump_error = max(max_pump_error, pump_error)
            if pump_error > 1e-5:
                violations["pump_physics"] += 1
            meter_error = abs(numeric[meter_col]-previous_meter-numeric[litres_col]/1000)
            max_meter_error = max(max_meter_error, meter_error)
            if meter_error > 1e-5:
                violations["meter_increment"] += 1
            previous_meter = numeric[meter_col]
            working_day = true_local.weekday() < 5 and true_local.date() not in holidays
            clock = true_local.hour*60 + true_local.minute
            primary_shift = working_day and 390 <= clock < 870
            evening_shift = working_day and 900 <= clock < 1350
            millwright_shift = working_day and 405 <= clock < 885
            if not primary_shift and (numeric[saw_col] > 1e-8 or numeric[planer_col] > 1e-8):
                violations["saw_or_planer_outside_roster"] += 1
            if "evening_secondary_kw" in numeric and not evening_shift and numeric["evening_secondary_kw"] > 1e-8:
                violations["secondary_outside_roster"] += 1
            if "maintenance_kw" in numeric and not millwright_shift and numeric["maintenance_kw"] > 1e-8:
                violations["maintenance_outside_roster"] += 1
            for field, actual in (("primary_shift", primary_shift), ("evening_shift", evening_shift), ("staffed_workday", working_day)):
                if field in row and int(row[field]) != int(actual):
                    violations["incorrect_"+field+"_flag"] += 1
            if "extraction_conveyors_kw" in numeric and not primary_shift and numeric["extraction_conveyors_kw"] > 1e-8:
                violations["conveyors_outside_primary_roster"] += 1
            if "feeder_id" in row and row["feeder_id"] != "F1":
                violations["incorrect_feeder"] += 1
            if "facility_id" in row and row["facility_id"] != "SYN-MILL01":
                violations["incorrect_facility"] += 1
            year = true_local.year
            stat = annual[year]
            stat["minutes"] += 1
            stat["energy_kwh"] += total/60
            stat["river_l"] += numeric[litres_col]
            stat["peak_1min_kw"] = max(stat["peak_1min_kw"], total)
            for component in components:
                stat["components_kwh"][component] += numeric[component]/60
                q_sum[component] += numeric[component]
            q_sum[total_col] += total
            h_sum += total
            days[true_local.date().isoformat()] += 1
            if count % 15 == 0:
                quarter_starts.append(expected)
            if count % 15 == 14:
                quarter_means.append(q_sum[total_col]/15)
                quarter_components.append({k:v/15 for k,v in q_sum.items()})
                q_sum.clear()
            if count % 30 == 29:
                half_means.append(h_sum/30)
                h_sum = 0.0
            count += 1
    checks["expected_rows"] = count == 1578240
    checks["complete_end_boundary"] = start + timedelta(minutes=count) == stop
    checks["roster_count"] = len(roster) == 7
    quarter_count = 0
    with open_csv(quarter_path) as handle:
        reader = csv.DictReader(handle)
        qu = pick(reader.fieldnames, "interval_start_utc", "timestamp_utc")
        qt = pick(reader.fieldnames, total_col, "total_kw", "site_total_kw", "mill_total_kw", "site_kw")
        for row in reader:
            if quarter_count >= len(quarter_means):
                violations["extra_quarter_rows"] += 1
                continue
            instant = datetime.fromisoformat(row[qu].replace("Z", "+00:00"))
            if instant != quarter_starts[quarter_count]:
                violations["quarter_timestamp"] += 1
            for c in components + [qt]:
                if c in row:
                    error = abs(float(row[c])-quarter_components[quarter_count][c])
                    max_15_error = max(max_15_error, error)
                    if error > 1e-5:
                        violations["minute_quarter_mean"] += 1
            quarter_count += 1
    checks["quarter_count"] = quarter_count == 105216
    checks["no_row_violations"] = not violations
    checks["leap_day_1440_minutes"] = days.get("2016-02-29") == 1440
    short_days = {d:n for d,n in days.items() if n == 1380}
    long_days = {d:n for d,n in days.items() if n == 1500}
    checks["three_spring_and_fall_days"] = len(short_days) == len(long_days) == 3
    checks["all_other_days_1440"] = all(n in (1380, 1440, 1500) for n in days.values())
    checks["annual_minutes"] = {y:s["minutes"] for y,s in annual.items()} == {2015:525600, 2016:527040, 2017:525600}
    checks["three_year_energy_target"] = abs(sum(s["energy_kwh"] for s in annual.values()) - 1354800) < 0.1
    checks["each_annual_energy_target"] = all(abs(s["energy_kwh"]-451600) < .1 for s in annual.values())
    checks["each_annual_withdrawal_500m3"] = all(abs(s["river_l"]-500000) < .001 for s in annual.values())
    manifest_path = minute_path.parent/"manifest.json"
    manifest = json.loads(manifest_path.read_text())
    boundary = manifest["boundary"]
    checks["manifest_site_feeder_boundary"] = (boundary["customer"] == "SYN-MILL01" and boundary["feeder"] == "F1" and boundary["net_import_kw"] == total_col and boundary["pump_included_once"] is True)
    checks["manifest_pump_parameters"] = manifest["assumptions"]["pump_head_m"] == head and manifest["assumptions"]["pump_efficiency"] == efficiency
    checks["quarter_means_do_not_exceed_minute_peak"] = max(quarter_means) <= max(s["peak_1min_kw"] for s in annual.values())
    checks["half_means_do_not_exceed_quarter_peak"] = max(half_means) <= max(quarter_means)
    result = {
        "passed": all(checks.values()), "checks": checks, "violations": dict(violations),
        "independent_of_generator": True,
        "coverage": {"rows":count,"first_utc":first_timestamp,"last_utc":last_timestamp,"local_days":len(days),"spring_days":short_days,"fall_days":long_days},
        "annual": dict(annual),
        "peaks_kw": {"one_minute": max(s["peak_1min_kw"] for s in annual.values()), "quarter_hour": max(quarter_means), "half_hour":max(half_means)},
        "max_errors": {"component_sum_kw":max_component_error,"pump_kw":max_pump_error,"meter_increment_m3":max_meter_error,"minute_quarter_mean_kw":max_15_error},
        "water": {"head_m":head,"efficiency":efficiency,"final_meter_m3":previous_meter},
        "boundary": boundary,
        "workbook": {"sha256":hashlib.sha256((ROOT.parent/"Design/Synthoria Home Inputs.xlsx").read_bytes()).hexdigest(), "roster_count":len(roster),"listed_holidays":len(holidays),"weekday_holidays":sum(d.weekday()<5 for d in holidays)},
        "files": {str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in (minute_path,quarter_path,manifest_path,ROOT/"generate_faux_mill.py")},
        "scope_limit": "Verifies saved data arithmetic/calendar/coverage; does not establish true industrial minute shapes, machine identities, equipment ratings or capacity.",
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minute", type=Path, default=ROOT/"Generated/faux-mill-minute-2015-2017.csv.gz")
    parser.add_argument("--quarter", type=Path, default=ROOT/"Generated/faux-mill-quarter-hour-2015-2017.csv.gz")
    parser.add_argument("--head-m", type=float, default=25.0)
    parser.add_argument("--efficiency", type=float, default=0.70)
    args = parser.parse_args()
    result = validate(args.minute, args.quarter, args.head_m, args.efficiency)
    output = ROOT/"Validation/independent-validation.json"
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    text = ["# Independent Faux Mill validation", "", "Result: **"+("PASS" if result["passed"] else "FAIL")+"**.", "", "The saved CSVs were read without importing the generator. UTC continuity, Vancouver civil offsets, shifts, workbook holidays, component sums, pump physics and meter increments were checked for every minute.", "", "| Year | Minutes | Site kWh | One-minute peak kW |", "| --- | ---: | ---: | ---: |"]
    for year, stat in result["annual"].items():
        text.append(f"| {year} | {stat['minutes']:,} | {stat['energy_kwh']:,.6f} | {stat['peak_1min_kw']:.6f} |")
    text += ["", "Peaks (kW): "+str(result["peaks_kw"])+".", "", "Maximum absolute reconciliation errors: "+str(result["max_errors"])+".", "", "Failed checks: "+str([k for k,v in result["checks"].items() if not v])+"; row violations: "+str(result["violations"])+".", "", result["scope_limit"], "", "Exact results, file hashes and DST dates are in `independent-validation.json`. Re-run with `python Validation/independent-validation.py` from Sawmill. Only the Python standard library is needed."]
    (ROOT/"Validation/independent-validation.md").write_text("\n".join(text)+"\n",encoding="utf-8")
    print(json.dumps({"passed":result["passed"],"checks":result["checks"],"violations":result["violations"],"max_errors":result["max_errors"]},indent=2))
    raise SystemExit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
