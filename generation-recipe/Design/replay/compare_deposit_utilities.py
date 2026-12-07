"""Compare a completed stratified replay with the reader-facing household utility files."""
import argparse
import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from hashlib import file_digest
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd


CLOCK = ["TIMESTAMP_UTC", "LOCAL_DATE", "LOCAL_TIME"]
N = 1096 * 1440
START = 1420099200
LOCAL = timezone(timedelta(hours=-8))
DAYS = np.array(pd.date_range("2015-01-01", periods=1096).strftime("%Y-%m-%d"), dtype=object)
TIMES = np.array([f"{i // 60:02}:{i % 60:02}:00" for i in range(1440)], dtype=object)


def verify_minutes(path, quantities):
    """Check each released integer against the underlying value to half a published unit."""
    start = 0
    for frame in pd.read_csv(path, chunksize=65536):
        stop = start + len(frame)
        minute = np.arange(start, stop)
        if stop > N or not np.array_equal(frame.TIMESTAMP_UTC, START + minute * 60):
            raise ValueError(f"{path.name}: incorrect UTC clock at chunk {start}")
        if not (np.array_equal(frame.LOCAL_DATE, DAYS[minute // 1440])
                and np.array_equal(frame.LOCAL_TIME, TIMES[minute % 1440])):
            raise ValueError(f"{path.name}: incorrect local clock at chunk {start}")
        columns = set(frame) - set(CLOCK)
        required = {"TOTAL", "HOT_WATER"}
        if "INDOOR" in quantities:
            required.add("INDOOR")
        if not required <= columns <= set(quantities):
            raise ValueError(f"{path.name}: unexpected columns {columns}")
        for name, values in quantities.items():
            expected = values[start:stop]
            if name not in columns:
                if np.any(expected):
                    raise ValueError(f"{path.name}: omitted nonzero {name}")
                continue
            actual = frame[name].to_numpy()
            if actual.dtype.kind not in "iu":
                raise ValueError(f"{path.name}: expected integer {name}")
            if name == "INDOOR":
                # Release defines indoor as the difference of rounded total and irrigation.
                if not np.array_equal(actual, frame.TOTAL - frame.get("IRRIGATION", 0)):
                    raise ValueError(f"{path.name}: indoor water balance")
            elif not np.all(np.abs(actual - expected) <= 0.500001):
                raise ValueError(f"{path.name}: {name} differs at chunk {start}")
        start = stop
    if start != N:
        raise ValueError(f"{path.name}: {start} minutes")


def verify_home(work, deposit, home, parcel, yard):
    house = f"house{home[-2:]}"
    folder = work / ".private/stratified-utilities-run/homes" / home
    with np.load(folder / "gas-results.npz") as gas, np.load(folder / "water-request-minute.npz") as water:
        gas_fields = {"TOTAL": "total_gas_GJ", "COOKING": "cooking_gas_GJ",
                      "HOT_WATER": "dhw_gas_GJ", "SPACE_HEATING": "space_heating_gas_GJ"}
        verify_minutes(deposit / f"{house}-gas.csv",
                       {field: gas[key] * 1e9 for field, key in gas_fields.items()})
        irrigation = np.zeros(N) if parcel is None else yard[:, parcel] * 1000
        indoor = water["domestic_L"] * 1000
        verify_minutes(deposit / f"{house}-water.csv", {
            "TOTAL": indoor + irrigation, "IRRIGATION": irrigation,
            "INDOOR": indoor, "HOT_WATER": gas["tank_draw_L"] * 1000})
    count = 0
    with (folder / "water-events.csv").open() as src, (deposit / f"{house}-water-events.csv").open() as dst:
        events, published = csv.DictReader(src), csv.DictReader(dst)
        if published.fieldnames != CLOCK + ["EVENT_ID", "FIXTURE", "VOLUME"]:
            raise ValueError(f"{house}: unexpected water event schema")
        for event, released in zip(events, published, strict=True):
            stamp = datetime.fromisoformat(event["timestamp_utc"])
            local = datetime.fromisoformat(event["datetime_local"])
            expected = [str(int(stamp.timestamp())), local.date().isoformat(), local.time().isoformat(),
                        event["event_id"], event["fixture"], str(round(Decimal(event["volume_in_release_L"]) * 1000))]
            if local != stamp or list(released.values()) != expected:
                raise ValueError(f"{house}: water event {event['event_id']}")
            count += 1
    if not count:
        raise ValueError(f"{house}: empty water event ledger")
    return count


def sha256(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def replay_gas_events(work, deposit):
    with (deposit / "release-inventory.csv").open(newline="") as stream:
        inventory = {row["FILENAME"]: row["SHA256"] for row in csv.DictReader(stream)}
    files = {}
    with TemporaryDirectory(dir=work) as scratch:
        for number in range(1, 57):
            home = f"SYN-H{number:02}"
            name = f"house{number:02}-gas-events.csv"
            source = work / ".private/stratified-utilities-run/homes" / home / "gas-events.csv"
            rebuilt = Path(scratch) / name
            count = 0
            with source.open(newline="") as src, rebuilt.open("w", newline="", encoding="utf-8") as dst:
                writer = csv.writer(dst, lineterminator="\r\n")
                writer.writerow(CLOCK + ["START_MILLISECOND", "EVENT_ID", "END_USE", "DURATION",
                                         "FUEL", "ACTIVITY_ID", "RIGHT_BOUNDARY_CENSORED"])
                for event in csv.DictReader(src):
                    start = datetime.fromisoformat(event["timestamp_utc"])
                    local = start.astimezone(LOCAL)
                    fuel = (Decimal(event["fuel_GJ"]) * 10**9).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    writer.writerow([int(start.timestamp()), local.date(), local.strftime("%H:%M:%S"),
                                     start.microsecond // 1000, event["event_id"], event["end_use"],
                                     event["duration_seconds"], fuel, event["activity_id"],
                                     event["right_boundary_censored"]])
                    count += 1
            generated = sha256(rebuilt)
            published = sha256(deposit / name)
            if not count or generated != published or published != inventory[name]:
                raise ValueError(f"{name}: empty log or SHA-256 mismatch")
            files[name] = {"events": count, "generated_sha256": generated, "deposit_sha256": published,
                           "inventory_sha256": inventory[name]}
    return {"source": "Per-home gas-events.csv outputs of the completed stratified replay",
            "files_checked": len(files), "events": sum(row["events"] for row in files.values()),
            "files": files}


def verify_bills(stage, deposit):
    fields = {"COMMODITY_CHARGE": "commodity_cad", "YEAR": "service_year", "NET_COST": "net_service_cost_cad", "TOTAL_BILLED": "total_cad",
              "BASIC_CHARGE": "basic_cad", "STEP1_CHARGE": "step1_energy_cad", "STEP2_CHARGE": "step2_energy_cad",
              "SURPLUS_PAYMENT": "annual_surplus_payment_cad", "PERIOD_END_EXCLUSIVE": "service_end_exclusive_local",
              "GRID_IMPORT": "grid_import_kWh", "GRID_EXPORT": "grid_export_kWh", "BILLED_ENERGY": "billed_energy_kWh"}
    counts = {}
    for kind in ("electricity", "gas", "water", "annual"):
        source = "utility-bills-annual.csv" if kind == "annual" else f"{kind}-bills.csv"
        with (stage / source).open() as src, (deposit / f"household-{kind}-bills.csv").open() as dst:
            counts[kind] = 0
            for row, released in zip(csv.DictReader(src), csv.DictReader(dst), strict=True):
                stamp = datetime.fromisoformat(row["timestamp_utc"])
                local = stamp.astimezone(LOCAL)
                derived = dict(zip(CLOCK, (str(int(stamp.timestamp())), local.date().isoformat(), local.time().isoformat())))
                if kind == "annual":
                    derived["NET_COST"] = row["net_utility_service_cost_cad"]
                if kind == "gas":
                    derived["CONSUMPTION"] = str(round(Decimal(row["consumption_GJ"]) * 10**9))
                for name, actual in released.items():
                    if name in derived:
                        expected = derived[name]
                    else:
                        key = fields.get(name, name.lower())
                        expected = row[key] if key in row else row[key + "_cad"]
                    if actual != expected:
                        raise ValueError(f"{kind} {row['home_id']} {row['timestamp_utc']} {name}: {expected} vs {actual}")
                counts[kind] += 1
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("deposit", type=Path)
    parser.add_argument("--gas-events-only", action="store_true", help="Run only the byte-level gas-event export check")
    args = parser.parse_args()
    gas_events = replay_gas_events(args.work, args.deposit)
    (args.work / "deposit-gas-events-replay.json").write_text(json.dumps(gas_events, indent=2) + "\n")
    if args.gas_events_only:
        return
    run = args.work / ".private/stratified-utilities-run"
    yard = np.load(run / "export-arrays/irrigation.npy", mmap_mode="r")
    with gzip.open(args.work / "final_dataset/lawn-water/parcel-minute-litres.csv.gz", "rt") as f:
        parcels = next(csv.reader(f))[1:]
    with (args.deposit / "home-placement.csv").open() as f:
        places = {r["HOME_ID"]: r["PARCEL_ID"] for r in csv.DictReader(f)}
    events = {}
    for i in range(1, 57):
        home = f"SYN-H{i:02}"
        parcel = places[home]
        index = parcels.index(parcel) if parcel in parcels and home not in {"SYN-H21", "SYN-H49"} else None
        events[home] = verify_home(args.work, args.deposit, home, index, yard)
    bills = verify_bills(run / "release-staging/household-utility-bills", args.deposit)
    if bills != {"electricity": 2016, "gas": 2016, "water": 168, "annual": 168}:
        raise ValueError(bills)
    result = {"checker": Path(__file__).name, "homes": len(events), "minutes_per_home": N, "minute_files": 112,
              "event_files": 112, "gas_event_files": gas_events["files_checked"], "gas_events": gas_events["events"], "water_events": sum(events.values()), "bill_files": 4, "bill_rows": bills,
              "minute_comparison": "UTC and local clocks, integer water mL and fuel J within half a unit plus 1e-6 for floating-point representation, and exact indoor water balance.",
              "events_and_bills": "All published fields matched."}
    (args.work / "deposit-utility-comparison.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
