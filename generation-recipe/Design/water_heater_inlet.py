"""Generate the shared daily inlet-water temperature for the 56 Synthoria tanks.

Run with Python 3 from any directory. The confirmed reference period pools all
2015–2017 hourly air temperatures from Castlegar A for the shared seasonal curve.
The production weather column includes the project's flagged interpolation.
Days and calendar months use local standard time (UTC−08:00, including summer).
"""

import csv
from datetime import datetime, timedelta, timezone
from itertools import chain
from math import isfinite, radians, sin
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
HOURLY = ROOT / "Article/pilot/2026-12-04-households/weather/castlegar-hourly-2015-2017.csv"
OUTPUT = ROOT / "final_dataset/household-cold-water-inlet-daily.csv"
LOCAL = timezone(timedelta(hours=-8))
START = datetime(2015, 1, 1, tzinfo=LOCAL)
END = datetime(2018, 1, 1, tzinfo=LOCAL)


def weather_statistics():
    """Mean of all hours and range of the twelve pooled calendar-month means (°C)."""
    months = [[] for _ in range(12)]
    expected = START
    with HOURLY.open(encoding="utf-8", newline="") as source:
        for row in csv.DictReader(source):
            hour = datetime.fromisoformat(row["datetime_local"])
            if hour != expected or hour.utcoffset() != LOCAL.utcoffset(None) or hour >= END:
                raise ValueError(f"Unexpected weather timestamp {row['datetime_local']}; expected {expected}")
            temperature = float(row["temperature"])
            if not isfinite(temperature):
                raise ValueError(f"Missing weather temperature at {hour}")
            months[hour.month - 1].append(temperature)
            expected += timedelta(hours=1)
    if expected != END:
        raise ValueError(f"Weather ends before the required final hour; next timestamp is {expected}")
    monthly_means = [fmean(values) for values in months]
    return fmean(chain.from_iterable(months)), max(monthly_means) - min(monthly_means)


def inlet_temperature(day_of_year, mean_air_c, monthly_range_c):
    """EnergyPlus water mains correlation, Northern Hemisphere, returned in °C.

    See EnergyPlus Engineering Reference, Water Systems / Water Mains Temperatures,
    and WeatherManager.cc, CalcWaterMainsTemp. The fitted coefficients use °F.
    """
    mean_f = 32.0 + 1.8 * mean_air_c
    range_f = 1.8 * monthly_range_c
    ratio = 0.4 + 0.01 * (mean_f - 44.0)
    lag_days = 35.0 - (mean_f - 44.0)
    phase = radians(0.986 * (day_of_year - 15.0 - lag_days) - 90.0)
    water_f = mean_f + 6.0 + ratio * range_f / 2.0 * sin(phase)
    return max(0.0, (water_f - 32.0) / 1.8)


def main():
    mean_air_c, monthly_range_c = weather_statistics()
    with TemporaryDirectory(dir=OUTPUT.parent) as staging:
        temporary = Path(staging) / OUTPUT.name
        with temporary.open("w", encoding="utf-8", newline="") as out:
            writer = csv.writer(out, lineterminator="\n")
            writer.writerow(["timestamp_utc", "datetime_local", "interval_end_utc_exclusive", "inlet_temperature_c"])
            for offset in range((END - START).days):
                day = START + timedelta(days=offset)
                # Calendar ordinal includes February 29 and reaches 366 in 2016.
                temperature = inlet_temperature(day.timetuple().tm_yday, mean_air_c, monthly_range_c)
                start_utc = day.astimezone(timezone.utc)
                end_utc = start_utc + timedelta(days=1)
                writer.writerow([
                    start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    day.isoformat(sep=" "),
                    end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    f"{temperature:.4f}",
                ])
        temporary.replace(OUTPUT)


if __name__ == "__main__":
    main()
