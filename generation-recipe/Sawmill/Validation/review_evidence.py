"""Independent, read-only evidence and staff-calendar checks (Python standard library).

Run from any directory: python3 Sawmill/Validation/review_evidence.py
The workbook is read from its OOXML values; source inputs are never rewritten.
"""

import csv
import hashlib
import json
import math
import statistics
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def workbook_rows(path):
    """Read cached string/numeric/boolean OOXML values with cell coordinates."""
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            shared = ["".join(x.itertext()) for x in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS)]
        targets = {x.attrib["Id"]: x.attrib["Target"] for x in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
        for sheet in ET.fromstring(z.read("xl/workbook.xml")).findall("m:sheets/m:sheet", NS):
            target = targets[sheet.attrib["{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"]]
            target = target.lstrip("/") if target.startswith("/") else "xl/" + target
            for row in ET.fromstring(z.read(target)).findall("m:sheetData/m:row", NS):
                values = {}
                for cell in row:
                    ctype = cell.attrib.get("t", "n")
                    v = cell.find("m:v", NS)
                    inline = cell.find("m:is", NS)
                    value = v.text if v is not None else "".join(inline.itertext()) if inline is not None else None
                    if value is not None:
                        if ctype == "s":
                            value = shared[int(value)]
                        elif ctype == "b":
                            value = value == "1"
                        elif ctype == "n":
                            value = float(value)
                            if value.is_integer():
                                value = int(value)
                    values[cell.attrib["r"]] = value
                yield sheet.attrib["name"], int(row.attrib["r"]), values


def percentile(values, q):
    x = sorted(values)
    p = (len(x) - 1) * q
    i = int(p)
    return x[i] + (x[min(i + 1, len(x) - 1)] - x[i]) * (p - i)


def main():
    workbook = ROOT / "Design/Synthoria Home Inputs.xlsx"
    roster, holidays = [], []
    for sheet, row, cells in workbook_rows(workbook):
        if sheet == "Adult Occupations" and cells.get(f"G{row}") == "Faux Mill":
            roster.append({"source_row": row, "source_range": f"B{row}:M{row}", "home_id": cells[f"B{row}"],
                           "adult_id": cells[f"C{row}"], "occupation": cells[f"E{row}"],
                           "workdays": cells[f"I{row}"], "paid_work_period": cells[f"J{row}"],
                           "notes": cells.get(f"M{row}") or ""})
        if sheet == "School Calendar" and cells.get(f"D{row}") == "Observed holiday":
            first = date(1899, 12, 30) + timedelta(days=cells[f"B{row}"])
            last = date(1899, 12, 30) + timedelta(days=cells[f"C{row}"])
            while first <= last:
                holidays.append({"date": first.isoformat(), "occasion": cells[f"E{row}"], "source_row": row})
                first += timedelta(days=1)
    assert len(roster) == 7
    holiday_dates = {date.fromisoformat(x["date"]) for x in holidays}
    calendar = {}
    for year in (2015, 2016, 2017):
        d = date(year, 1, 1)
        weekdays = workdays = 0
        while d.year == year:
            weekdays += d.weekday() < 5
            workdays += d.weekday() < 5 and d not in holiday_dates
            d += timedelta(days=1)
        calendar[str(year)] = {"ordinary_weekdays": weekdays, "weekday_holiday_exclusions": weekdays - workdays,
                               "staffed_production_days": workdays, "saw_or_planer_shift_hours": workdays * 8}

    tarma = ROOT / "Sawmill/Data/Maderera San Cristobal/quarter-hour-readings.csv"
    groups = defaultdict(list)
    keys = set()
    hours = defaultdict(lambda: defaultdict(dict))
    with tarma.open() as f:
        for row in csv.DictReader(f):
            key = row["supply_id"], row["interval_end_local"]
            assert key not in keys
            keys.add(key)
            value = float(row["mean_active_power_kw"]) if row["mean_active_power_kw"].strip() else None
            assert value is None or math.isfinite(value) and value >= 0
            groups[row["supply_id"]].append(value)
            start = datetime.fromisoformat(row["interval_end_local"]) - timedelta(minutes=15)
            if start.weekday() < 5 and 7 <= start.hour < 18:
                hours[row["supply_id"]][start.replace(minute=0)][start.minute] = value
    tarma_summary = {}
    for supply, values in groups.items():
        valid = [x for x in values if x is not None]
        blocks = [[h.get(m) for m in (0, 15, 30, 45)] for h in hours[supply].values()]
        blocks = [h for h in blocks if None not in h]
        tarma_summary[supply] = {"printed_slots": len(values), "numeric_observations": len(valid),
                                 "blank_slots": len(values) - len(valid), "recorded_zeros": valid.count(0),
                                 "peak_kw": max(valid), "valid_interval_energy_kwh": sum(valid) / 4,
                                 "complete_selected_hour_blocks": len(blocks),
                                 "block_positive_p90_kw": percentile([x for b in blocks for x in b if x > 0], .9)}

    pan = ROOT / "Sawmill/Data/Pan Pac Whirinaki/grid-offtake-2015-2017.csv"
    daily = defaultdict(list)
    annual = defaultdict(lambda: {"half_hours": 0, "energy_kwh": 0., "peak_kw": 0.})
    last = None
    zeros = 0
    with pan.open() as f:
        for row in csv.DictReader(f):
            instant = datetime.fromisoformat(row["interval_start_utc"].replace("Z", "+00:00"))
            if last is not None:
                assert instant - last == timedelta(minutes=30)
            last = instant
            kw, kwh = float(row["mean_grid_offtake_kw"]), float(row["grid_offtake_kwh"])
            assert math.isfinite(kw) and kw >= 0 and kw == kwh * 2
            daily[row["trading_date"]].append(kw)
            y = annual[row["trading_date"][:4]]
            y["half_hours"] += 1
            y["energy_kwh"] += kwh
            y["peak_kw"] = max(y["peak_kw"], kw)
            zeros += kw == 0
    medians = [statistics.median(daily[d]) for d in sorted(daily)]
    x, y = medians[:-1], medians[1:]
    mx, my = statistics.mean(x), statistics.mean(y)
    rho = sum((a-mx)*(b-my) for a,b in zip(x,y)) / math.sqrt(sum((a-mx)**2 for a in x)*sum((b-my)**2 for b in y))
    step = statistics.median(abs(b-a)/a for a,b in zip(x,y))
    out = {"review_date": "2026-12-04", "workbook": {"path": str(workbook.relative_to(ROOT)), "sha256": sha(workbook),
           "roster_sheet": "Adult Occupations", "roster": roster, "calendar_rule_cell": "B8",
           "holiday_sheet": "School Calendar", "holidays": holidays, "annual_calendar": calendar},
           "tarma": {"sha256": sha(tarma), "supplies": tarma_summary, "duplicate_keys": 0},
           "pan_pac": {"sha256": sha(pan), "annual": dict(annual), "daily_interval_counts": dict(Counter(map(len, daily.values()))),
                       "days": len(daily), "recorded_zeros": zeros, "daily_lag1_correlation": rho,
                       "median_absolute_daily_fractional_change": step, "continuity": "all adjacent UTC intervals are 30 minutes"},
           "sources": [
               {"id": "tarma", "author": "CENERGIA for Osinergmin", "year": 2013,
                "url": "https://www2.osinergmin.gob.pe/ProcReg/VAD/VAD2013/Recursos/7.8-Publicaci%C3%B3n%20Proyecto%20VAD/Anexo%2009%20-%20Caracterizaci%C3%B3n/ST3_Sistema%20Tarma%20Chanchamayo.pdf",
                "locator": "PDF pp. 186, 194", "citation_type": "institutional report; no associated journal paper identified",
                "reuse": "No identified open-data licence in existing provenance; original PDF could not be reloaded in independent review."},
               {"id": "pan_pac", "author": "Electricity Authority (New Zealand); underlying meter supplier EMS (Transpower)",
                "url": "https://www.emi.ea.govt.nz/Wholesale/Datasets/Metered_data/Grid_export",
                "citation_type": "institutional metering release; no associated journal paper identified",
                "attribution": "www.emi.ea.govt.nz provided by the Electricity Authority (New Zealand)",
                "reuse_terms_url": "https://www.emi.ea.govt.nz/LegalInformation",
                "reuse": "CC BY 4.0 default with third-party exclusions; scope for these EMS readings not independently resolved."},
               {"id": "nrcan", "author": "Meil, Bushi, Garrahan, Aston, Gingras and Elustondo", "year": 2009,
                "federal_edition_year": 2010, "title": "Status of Energy Use in the Canadian Wood Products Sector",
                "url": "https://publications.gc.ca/collections/collection_2011/rncan-nrcan/M144-214-2009-eng.pdf",
                "locator": "Table 3-2, footnotes 8 and 10", "citation_type": "institutional report"},
               {"id": "milota_puettmann", "author": "Milota and Puettmann", "year": 2017,
                "title": "Life-Cycle Assessment for the Cradle-to-Gate Production of Softwood Lumber in the Pacific Northwest and Southeast Regions",
                "journal": "Forest Products Journal", "volume": "67", "pages": "331–342",
                "doi": "10.13073/FPJ-D-16-00062", "url": "https://doi.org/10.13073/FPJ-D-16-00062",
                "citation_type": "associated journal paper DOI"},
               {"id": "mill_river", "author": "Rick Thibodeau", "year": 2013,
                "title": "Applying Data Analytics to Overcome Efficiency Measure Implementation Barriers in an Industrial Production Facility: A Case Study",
                "url": "https://www.aceee.org/wp-content/uploads/proceedings-1980-2020/2013/1_071.pdf",
                "locator": "PDF p. 2", "citation_type": "conference case study", "interval_data_used": False},
               {"id": "hue", "author": "Stephen Makonin", "year": 2019,
                "title": "HUE: The hourly usage of energy dataset for buildings in British Columbia",
                "journal": "Data in Brief", "volume": "23", "article": "103744",
                "doi": "10.1016/j.dib.2019.103744", "url": "https://doi.org/10.1016/j.dib.2019.103744",
                "citation_type": "associated journal data paper DOI", "use": "workbook holiday-calendar lineage only"}],
           "sizing": {"annual_nominal_board_feet_assumption": 4_000_000, "kwh_per_thousand_nominal_board_feet": 112.90,
                      "annual_target_kwh": 4_000_000/1000*112.90, "actual_finished_m3_per_mfbm": 1.594,
                      "annual_actual_finished_m3": 6376,
                      "caveat": "NRCan Table 3-2 net electricity includes sales from one cogenerating sample mill; annual net import scenario anchor, not validated Faux Mill production or connected equipment rating."}}
    dest = Path(__file__).with_name("evidence-review.json")
    dest.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n")
    print(dest)
    print(json.dumps({"calendar": calendar, "tarma": tarma_summary, "pan_pac": out["pan_pac"]}, indent=2))


if __name__ == "__main__":
    main()
