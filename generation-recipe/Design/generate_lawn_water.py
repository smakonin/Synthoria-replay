"""Generate fixed-clock lawn demand from the approved parcel schedule and ECCC rain."""
import csv
import gzip
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

DESIGN = Path(__file__).resolve().parent
OUT = DESIGN.parent / "final_dataset" / "lawn-water"
OBS = DESIGN.parent / ".private/precipitation-coverage/daily-observations.csv.gz"
DAY = timedelta(days=1)
DATES = [date(2015, 1, 1) + i * DAY for i in range(1096)]
CLOCK = [f"{m//60:02}:{m%60:02}:00-08:00" for m in range(1440)]


def load_rain():
    stations = {"1141455": {}, "1141457": {}}
    with gzip.open(OBS, "rt") as f:
        for row in csv.DictReader(f):
            if row["CLIMATE_IDENTIFIER"] in stations:
                station = stations[row["CLIMATE_IDENTIFIER"]]
                day = date.fromisoformat(row["LOCAL_DATE"][:10])
                assert day not in station
                station[day] = row
    rain = {}
    with (OUT / "castlegar-daily-rain.csv").open("w") as f:
        writer = csv.writer(f)
        writer.writerow(["local_date", "airport_rain_mm", "airport_flag", "source_climate_id", "rain_mm", "rain_flag"])
        for day in DATES:
            airport = stations["1141455"].get(day, {})
            key = "1141455" if airport.get("TOTAL_RAIN") else "1141457"
            r = stations[key][day]
            value = Decimal(r["TOTAL_RAIN"])
            assert value.is_finite() and value >= 0 and r["TOTAL_RAIN_FLAG"] != "M"
            writer.writerow([day, airport.get("TOTAL_RAIN", ""), airport.get("TOTAL_RAIN_FLAG", ""), key, value, r["TOTAL_RAIN_FLAG"]])
            rain[day] = value
    return rain


def generate():
    OUT.mkdir(exist_ok=True)
    rain = load_rain()
    with (DESIGN / "proposed-parcel-sprinkling-schedule.csv").open() as f:
        parcels = list(csv.DictReader(f))
    ids = [p["parcel_id"] for p in parcels]
    assert len(set(ids)) == len(ids) == 41
    irrigation = [dict() for p in parcels]
    totals = Counter()
    with gzip.open(OUT / "parcel-minute-litres.csv.gz", "wt", compresslevel=3) as minute, (OUT / "sprinkling-events.csv").open("w") as events:
        minute.write("timestamp," + ",".join(ids) + "\n")
        log = csv.writer(events)
        log.writerow(["date", "parcel_id", "start_utc_minus_08", "rain_3d_mm", "rain_7d_mm", "prior_irrigation_7d_mm", "minutes_per_zone", "applied_mm", "litres"])
        zeros = ",".join(["0"] * len(ids))
        for day in DATES:
            active = {}
            if 5 <= day.month <= 9:
                past = [day - n * DAY for n in range(1, 8)]
                rain3 = sum(rain[d] for d in past[:3])
                rain7 = sum(rain[d] for d in past)
                for i, p in enumerate(parcels):
                    field = "may_sep_day" if day.month in (5, 9) else "jun_aug_days"
                    if day.strftime("%a") not in p[field].split("|"):
                        continue
                    prior = sum(irrigation[i].get(d, 0) for d in past)
                    runtime = max(0, int(min(10-rain3, 25-rain7-prior)*4))
                    depth = Decimal(runtime)/4
                    irrigation[i][day] = depth
                    area, zones = int(p["lawn_m2"]), int(p["zones"])
                    volume = depth * area
                    start = p["start_utc_minus_08"]
                    hour, minutes = map(int, start.split(":"))
                    offset = 60*hour + minutes
                    log.writerow([day, ids[i], start, rain3, rain7, prior, runtime, depth, volume])
                    totals[day.year] += volume
                    # Difference cumulative millilitres so rounding conserves event volume.
                    previous = 0
                    for t in range(runtime*zones):
                        cumulative = round(Decimal((t+1)*area*250)/zones)
                        row = active.setdefault(offset+t, ["0"]*len(ids))
                        row[i] = str(Decimal(cumulative-previous)/1000)
                        previous = cumulative
                    assert previous == volume*1000
            prefix = day.isoformat() + "T"
            minute.writelines(prefix + clock + "," + (",".join(active[t]) if t in active else zeros) + "\n" for t, clock in enumerate(CLOCK))
    print(totals)


if __name__ == "__main__":
    generate()
