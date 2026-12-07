"""Read measured reference files for Faux Mill. All times in Tarma are interval-ending."""

import csv
import hashlib
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np


SUPPLIES = ("71141180", "71161914")
QUARTER_HOUR = timedelta(minutes=15)
HALF_HOUR = timedelta(minutes=30)


def _tarma_blocks(path):
    """Keep complete, clock-aligned weekday hours starting from 07:00 through 17:00."""
    hours = {supply: defaultdict(dict) for supply in SUPPLIES}
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            supply = row["supply_id"]
            if supply not in hours:
                raise ValueError(f"Unexpected Tarma supply {supply}")
            start = datetime.fromisoformat(row["interval_end_local"]) - QUARTER_HOUR
            if start.utcoffset() != timedelta(hours=-5) or start.date().isoformat() != row["source_date"]:
                raise ValueError(f"Invalid Tarma local date or offset for {start}")
            if start.minute % 15 or start.second or start.microsecond:
                raise ValueError(f"Invalid Tarma quarter-hour boundary at {start}")
            if start.weekday() >= 5 or not 7 <= start.hour < 18:
                continue
            hour = start.replace(minute=0)
            quarters = hours[supply][hour]
            if start.minute in quarters:
                raise ValueError(f"Duplicate Tarma timestamp for {supply} at {start}")
            raw = row["mean_active_power_kw"].strip()
            value = float(raw) if raw else None
            if value is not None and (not np.isfinite(value) or value < 0):
                raise ValueError(f"Invalid Tarma reading for {supply} at {start}")
            quarters[start.minute] = value

    blocks, summary = {}, {}
    for supply, by_hour in hours.items():
        complete = []
        for hour in sorted(by_hour):
            values = [by_hour[hour].get(minute) for minute in (0, 15, 30, 45)]
            if None not in values:
                complete.append(values)
        observations = np.asarray(complete, dtype=float)
        positive = observations[observations > 0]
        if not positive.size:
            raise ValueError(f"No positive readings in complete daytime blocks for {supply}")
        scale = float(np.percentile(positive, 90))
        blocks[supply] = np.clip(observations / scale, 0.0, 1.0)
        summary[supply] = {
            "n_blocks": len(complete),
            "n_observations": int(observations.size),
            "n_positive_observations": int(positive.size),
            "n_all_zero_blocks": int(np.count_nonzero(np.all(observations == 0, axis=1))),
            "positive_p90_kw": scale,
        }
    return blocks, summary


def _pan_pac_daily(path):
    """Calculate statistics of source-local daily medians, with both DST folds retained."""
    zone = ZoneInfo("Pacific/Auckland")
    first_day, stop_day = date(2015, 1, 1), date(2018, 1, 1)
    next_utc = datetime.combine(first_day, time.min, zone).astimezone(timezone.utc)
    stop_utc = datetime.combine(stop_day, time.min, zone).astimezone(timezone.utc)
    by_day = defaultdict(list)
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            instant = datetime.fromisoformat(row["interval_start_utc"].replace("Z", "+00:00"))
            if instant != next_utc or instant >= stop_utc:
                raise ValueError(f"Missing, duplicate or out-of-range Pan Pac interval near {next_utc}")
            day = instant.astimezone(zone).date()
            if day.isoformat() != row["trading_date"]:
                raise ValueError(f"Pan Pac trading date disagrees with timestamp at {instant}")
            power = float(row["mean_grid_offtake_kw"])
            if not np.isfinite(power) or power < 0:
                raise ValueError(f"Invalid Pan Pac power at {instant}")
            by_day[day].append(power)
            next_utc += HALF_HOUR
    if next_utc != stop_utc or len(by_day) != (stop_day - first_day).days:
        raise ValueError("Expected all 2015–2017 Pan Pac half-hours")
    medians = np.array([np.median(values) for values in by_day.values()])
    if np.any(medians[:-1] <= 0) or np.ptp(medians[:-1]) == 0 or np.ptp(medians[1:]) == 0:
        raise ValueError("Daily medians must support fractional changes and correlation")
    rho = float(np.corrcoef(medians[:-1], medians[1:])[0, 1])
    step = float(np.median(np.abs(np.diff(medians)) / medians[:-1]))
    return rho, step, len(medians)


def load_evidence(data_dir):
    """Return normalized blocks by supply, daily lag-one correlation, median step and provenance."""
    data_dir = Path(data_dir)
    tarma = data_dir / "Maderera San Cristobal" / "quarter-hour-readings.csv"
    pan_pac = data_dir / "Pan Pac Whirinaki" / "grid-offtake-2015-2017.csv"
    blocks, supplies = _tarma_blocks(tarma)
    rho, step, days = _pan_pac_daily(pan_pac)
    evidence = {
        "tarma": {
            "sha256": hashlib.sha256(tarma.read_bytes()).hexdigest(),
            "supplies": supplies,
        },
        "pan_pac": {
            "sha256": hashlib.sha256(pan_pac.read_bytes()).hexdigest(),
            "n_local_days": days,
            "daily_lag1_correlation": rho,
            "median_absolute_daily_fractional_change": step,
        },
    }
    return blocks, rho, step, evidence
