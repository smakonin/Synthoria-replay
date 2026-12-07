"""Export and verify wide indoor-temperature and occupancy CSVs from a full run."""
import argparse
import hashlib
import json
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
from openpyxl import load_workbook

from production_io import input_csv


HOMES = [f"SYN-H{number:02d}" for number in range(1, 57)]
START = np.datetime64("2015-01-01T08:00:00")
END = np.datetime64("2018-01-01T08:00:00")
SIZE = int((END - START) / np.timedelta64(1, "m"))
BATCH = 64_000
CLOCK = ["timestamp_utc", "datetime_local"]
OUTPUTS = {"indoor_C": "household-indoor-temperature-minute.csv",
           "occupants": "household-occupancy-minute.csv"}


def calendar():
    ticks = START + np.arange(SIZE) * np.timedelta64(1, "m")
    utc = np.datetime_as_string(ticks, unit="s", timezone="UTC").astype(object)
    local = np.datetime_as_string(ticks - np.timedelta64(8, "h"), unit="s")
    local = np.char.add(np.char.replace(local, "T", " "), "-08:00").astype(object)
    return utc, local


def roster(path):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = book["Home Inputs"]
        sheet.reset_dimensions()
        rows = iter(sheet.values)
        for _ in range(7):
            headers = next(rows)
        keys = [headers.index(k) for k in ("Synthoria home ID", "Adults", "Children")]
        return {r[keys[0]]: r[keys[1]] + r[keys[2]]
                for r in rows if r[keys[0]] in HOMES}
    finally:
        book.close()


def load_home(raw, home, population, dates, scratch):
    base = raw / home[4:] / home
    path = input_csv(base / "minute.csv")
    temp = np.lib.format.open_memmap(scratch / f"{home}-indoor_C.npy", mode="w+",
                                     dtype="float64", shape=(SIZE,))
    occupancy = np.lib.format.open_memmap(scratch / f"{home}-occupants.npy", mode="w+",
                                          dtype="int16", shape=(SIZE,))
    pos = 0
    previous_end = 21.
    for frame in pd.read_csv(path, usecols=CLOCK + ["indoor_C", "end_indoor_C", "occupants"],
                             chunksize=BATCH, float_precision="round_trip"):
        stop = pos + len(frame)
        if stop > SIZE or any(not np.array_equal(frame[k].values, t[pos:stop])
                              for k, t in zip(CLOCK, dates)):
            raise ValueError(f"{home}: invalid source timestamp at or after row {pos + 1}")
        start_t = frame.indoor_C.to_numpy()
        end_t = frame.end_indoor_C.to_numpy()
        people = frame.occupants.to_numpy()
        if not np.isfinite(start_t).all() or not np.isfinite(end_t).all():
            raise ValueError(f"{home}: missing indoor temperature")
        if start_t[0] != previous_end or not np.array_equal(start_t[1:], end_t[:-1]):
            raise ValueError(f"{home}: start-of-minute temperature discontinuity")
        if not np.equal(people, np.floor(people)).all() or not frame.occupants.between(0, population).all():
            raise ValueError(f"{home}: invalid resident count")
        temp[pos:stop], occupancy[pos:stop] = start_t, people
        previous_end = end_t[-1]
        pos = stop
    if pos != SIZE:
        raise ValueError(f"{home}: incomplete source coverage ({pos} rows)")
    temp.flush()
    occupancy.flush()


def audit(path, columns, dates):
    """Compare the full wide CSV, including each household reading, to source."""
    if not path.exists():
        return {"exists": False, "matches": False}
    rows = 0
    bad_times = 0
    differences = 0
    with pd.read_csv(path, chunksize=BATCH, float_precision="round_trip") as reader:
        for frame in reader:
            if list(frame.columns) != CLOCK + HOMES:
                return {"exists": True, "valid_columns": False, "matches": False}
            stop = rows + len(frame)
            if stop > SIZE:
                return {"exists": True, "too_many_rows": True, "matches": False}
            utc, local = dates
            utc_times = frame.timestamp_utc.str.replace(" ", "T", regex=False).str.replace(
                "+00:00", "Z", regex=False).to_numpy()
            local_times = frame.datetime_local.str.replace("T", " ", regex=False).to_numpy()
            bad_times += np.count_nonzero((utc_times != utc[rows:stop]) |
                                          (local_times != local[rows:stop]))
            for home, col in zip(HOMES, columns):
                differences += np.count_nonzero(frame[home].values != col[rows:stop])
            rows = stop
    return {"exists": True, "valid_columns": True, "rows": rows,
            "rows_with_wrong_timestamps": int(bad_times),
            "mismatched_values_in_present_rows": int(differences),
            "matches": bool(rows == SIZE and bad_times == 0 and differences == 0)}


def write_state(path, field, columns, dates):
    with path.open("w", newline="") as stream:
        for pos in range(0, SIZE, BATCH):
            span = slice(pos, pos + BATCH)
            values = {k: v[span] for k, v in zip(CLOCK, dates)}
            values.update({k: v[span] for k, v in zip(HOMES, columns)})
            pd.DataFrame(values).to_csv(stream, index=False, header=pos == 0,
                                        float_format="%.6f" if field == "indoor_C" else None)


def export(raw, release, workers):
    dates = calendar()
    # Native generator uses pandas' default UTC offset and space between date and time.
    raw_utc = np.char.replace(np.asarray(dates[0], dtype="U20"), "T", " ")
    raw_utc = np.char.replace(raw_utc, "Z", "+00:00").astype(object)
    counts = roster(release / "Synthoria Home Inputs.xlsx")
    if set(counts) != set(HOMES):
        raise ValueError("Incomplete household roster")
    report = {"homes": len(HOMES), "minutes_per_home": SIZE, "first_utc": dates[0][0],
              "last_utc": dates[0][-1], "initial_indoor_C": 21,
              "local_offset": "-08:00", "fields": {}}
    with tempfile.TemporaryDirectory(dir=release, prefix=".household-states-") as work:
        work = Path(work)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            jobs = [pool.submit(load_home, raw, home, counts[home], (raw_utc, dates[1]), work)
                    for home in HOMES]
            for job in jobs:
                job.result()
        replacements = []
        for field, filename in OUTPUTS.items():
            columns = [np.load(work / f"{h}-{field}.npy", mmap_mode="r") for h in HOMES]
            current = release / filename
            previous = audit(current, columns, dates)
            checked = current
            if not previous["matches"]:
                checked = work / filename
                write_state(checked, field, columns, dates)
            result = previous if checked == current else audit(checked, columns, dates)
            if not result["matches"]:
                raise RuntimeError(f"{filename}: failed readback: {result}")
            with checked.open("rb") as stream:
                checksum = hashlib.file_digest(stream, "sha256").hexdigest()
            report["fields"][field] = {"file": filename, "before": previous, "after": result,
                                       "sha256": checksum}
            if checked != current:
                replacements.append((checked, current))
        # Both complete files have passed readback before either public path changes.
        backups = {}
        try:
            for staged, current in replacements:
                if current.exists():
                    backup = work / (current.name + ".previous")
                    os.link(current, backup)
                else:
                    backup = None
                os.replace(staged, current)
                backups[current] = backup
        except BaseException:
            for current, backup in backups.items():
                if backup is None:
                    current.unlink()
                else:
                    os.replace(backup, current)
            raise
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("raw", type=Path)
    p.add_argument("release", type=Path)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--report", type=Path, required=True)
    args = p.parse_args()
    proof = export(args.raw, args.release, args.workers)
    args.report.write_text(json.dumps(proof, indent=2) + "\n")
    print(json.dumps(proof, indent=2))
