"""Generate Grasshoppers site utility scenarios. Requires numpy and pandas."""
from pathlib import Path
import json

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "final_dataset/facilities-fixed"
WEATHER = ROOT / "Article/pilot/2026-12-04-households/weather/castlegar-hourly-2015-2017.csv"
FILE = OUT / "grasshoppers-water-gas-minute.csv.gz"


def gas_allocation(opened, temperature, water):
    """Allocate the full-period gas input budget in MJ to each minute."""
    heating = np.maximum(0, np.where(opened, 16, 10) - temperature)
    budget = 2186 * 0.1054804 * 1000 * len(water) / (365 * 1440)
    return budget * 0.8 * heating / heating.sum(), budget * 0.2 * water / water.sum(), budget


def generate():
    station = pd.read_csv(OUT / "grasshoppers-minute.csv", usecols=["timestamp_utc", "datetime_local"])
    utc = pd.DatetimeIndex(pd.to_datetime(station.timestamp_utc, utc=True))
    expected = pd.date_range("2015-01-01 08:00", periods=1578240, freq="min", tz="UTC")
    assert utc.equals(expected)
    local = utc.tz_convert("Etc/GMT+8")
    assert np.array_equal(local.strftime("%Y-%m-%d %H:%M:%S-08:00"), station.datetime_local)
    opened = (local.hour >= 5) & (local.hour < 23)
    weather = pd.read_csv(WEATHER, usecols=["timestamp_utc", "temperature"])
    hourly = weather.set_index(pd.to_datetime(weather.timestamp_utc, utc=True)).temperature
    temperature = hourly.reindex(utc.floor("h")).to_numpy()
    assert np.isfinite(temperature).all()

    rng = np.random.default_rng(20150101)
    # Aggregate short draws with overlapping events permitted.
    water = np.zeros(len(utc))
    starts = np.flatnonzero(opened & (rng.random(len(utc)) < 0.35))
    volumes = rng.uniform(3, 15, len(starts))
    durations = rng.integers(1, 4, len(starts))
    closing = 23 * 60 - (local.hour * 60 + local.minute).to_numpy()[starts]
    durations = np.minimum(durations, closing)
    for offset in range(3):
        active = durations > offset
        water[starts[active] + offset] += volumes[active] / durations[active]
    targets = {}
    for year in (2015, 2016, 2017):
        mask = local.year == year
        target = opened[mask].sum() / 60 * 56 * 3.785411784
        water[mask] *= target / water[mask].sum()
        targets[year] = target

    # Gas input, not delivered heat. Calibrate over the full period so
    # colder years can genuinely use more than warmer years.
    space_gas, water_gas, gas_budget = gas_allocation(opened, temperature, water)
    gas = space_gas + water_gas
    station["water_l"] = water
    station["natural_gas_mj"] = gas
    station.to_csv(FILE, index=False, float_format="%.8f",
                   compression={"method": "gzip", "mtime": 0, "compresslevel": 3})

    check = pd.read_csv(FILE)
    assert check.iloc[:, :2].equals(station.iloc[:, :2])
    values = check[["water_l", "natural_gas_mj"]].to_numpy()
    assert np.isfinite(values).all() and (values >= 0).all()
    assert (check.water_l[~opened] == 0).all()
    assert abs(check.natural_gas_mj.sum() - gas_budget) < 0.01
    report = {"rows": len(check), "clock": "fixed UTC-08:00", "annual": {}}
    for year, target in targets.items():
        mask = local.year == year
        assert abs(check.water_l[mask].sum() - target) < 0.01
        report["annual"][year] = {
            "water_m3": round(check.water_l[mask].sum() / 1000, 3),
            "gas_GJ": round(check.natural_gas_mj[mask].sum() / 1000, 3),
            "closed_hours_gas_GJ": round(check.natural_gas_mj[mask & ~opened].sum() / 1000, 3)}
    (OUT / "grasshoppers-water-gas-validation.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))


if __name__ == "__main__":
    generate()
