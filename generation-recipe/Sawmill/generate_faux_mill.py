"""Reproducible Faux Mill scenario, not recovery of unobserved industrial minutes.

Run: python Sawmill/generate_faux_mill.py
Requires numpy; optional figures use matplotlib. Inputs are never modified.
"""

import argparse
import csv
import gzip
import hashlib
import io
import json
import math
import platform
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from load_evidence import load_evidence
from river_intake import pump_minute
from Validation.review_evidence import workbook_rows

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
ZONE = ZoneInfo("America/Vancouver")
SEED = 20261204
METHOD = "FauxMill-EPQ-v1: scheduled components with energy-preserving quarter-hour innovations"
COMPONENTS = ("saw_line_kw", "planer_kw", "extraction_conveyors_kw", "evening_secondary_kw",
              "kilns_kw", "maintenance_kw", "site_services_kw", "river_pump_kw")
AMPLITUDES = np.array([.30, .25, .15, .25, .04, .20, .03])
ANNUAL_KWH = 451600.
ANNUAL_KILN_KWH = 75000.
ANNUAL_RIVER_L = 500000.
HEAD_M, EFFICIENCY = 25., .70


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def json_write(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def gzip_csv(path, header, rows):
    """Stable gzip metadata permits byte-for-byte replay on the recorded runtime."""
    with path.open("wb") as raw:
        with gzip.GzipFile(filename="", fileobj=raw, mode="wb", compresslevel=6, mtime=0) as zipped:
            with io.TextIOWrapper(zipped, encoding="utf-8", newline="") as text:
                writer = csv.writer(text, lineterminator="\n")
                writer.writerow(header)
                writer.writerows(rows)


def read_calendar():
    roster, holidays = [], {}
    for sheet, row, cells in workbook_rows(ROOT / "Design/Synthoria Home Inputs.xlsx"):
        if sheet == "Adult Occupations" and cells.get(f"G{row}") == "Faux Mill":
            roster.append({"home_id": cells[f"B{row}"], "occupation": cells[f"E{row}"],
                           "workdays": cells[f"I{row}"], "shift": cells[f"J{row}"], "row": row})
        if sheet == "School Calendar" and cells.get(f"D{row}") == "Observed holiday":
            first = date(1899, 12, 30) + timedelta(days=cells[f"B{row}"])
            last = date(1899, 12, 30) + timedelta(days=cells[f"C{row}"])
            while first <= last:
                holidays[first] = cells[f"E{row}"]
                first += timedelta(days=1)
    assert len(roster) == 7
    expected = {"Sawyer": "06:30–14:30", "Planer operator": "06:30–14:30",
                "Kiln operator": "06:15–14:15", "Industrial millwright": "06:45–14:45"}
    for person in roster:
        assert person["workdays"] == "Mon–Fri"
        assert person["shift"] == expected.get(person["occupation"], "15:00–22:30")
    return roster, holidays


def bounded_innovations(rng, n_quarters, persistence=.65):
    """Mean zero per quarter, absolute value <=1; not fitted to minute ground truth."""
    draws = rng.normal(size=(n_quarters, 15))
    # An independent stationary initial state for each block avoids a hidden burn-in.
    for minute in range(1, 15):
        draws[:, minute] = persistence * draws[:, minute-1] + math.sqrt(1-persistence**2) * draws[:, minute]
    draws -= draws.mean(axis=1, keepdims=True)
    draws /= np.maximum(np.max(np.abs(draws), axis=1, keepdims=True), 1.e-12)
    return draws


def generate(out):
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(SEED)
    blocks, rho, step, evidence = load_evidence(HERE / "Data")
    roster, holidays = read_calendar()
    start = datetime(2015, 1, 1, tzinfo=ZONE).astimezone(timezone.utc)
    stop = datetime(2018, 1, 1, tzinfo=ZONE).astimezone(timezone.utc)
    nq = int((stop-start).total_seconds() / 900)
    assert nq == 105216
    utc = [start + timedelta(minutes=15*i) for i in range(nq)]
    local = [t.astimezone(ZONE) for t in utc]
    days = [date(2015, 1, 1) + timedelta(days=i) for i in range(1096)]
    day_index = {d: i for i, d in enumerate(days)}
    di = np.array([day_index[t.date()] for t in local])
    years = np.array([t.year for t in local])
    clock = np.array([t.hour*60+t.minute for t in local])
    workday = np.array([d.weekday() < 5 and d not in holidays for d in days])
    staffed = workday[di]
    primary = staffed & (clock >= 390) & (clock < 870)
    evening = staffed & (clock >= 900) & (clock < 1350)
    millwright = staffed & (clock >= 405) & (clock < 885)
    primary_break = ((clock >= 570) & (clock < 585)) | ((clock >= 720) & (clock < 750))
    evening_break = ((clock >= 1110) & (clock < 1140)) | ((clock >= 1260) & (clock < 1275))
    primary_run, evening_run = primary & ~primary_break, evening & ~evening_break

    # Whirinaki contributes ONLY dimensionless day-scale persistence and step size.
    stationary_sd = step / (.6744897501960817 * math.sqrt(2*(1-rho)))
    log_daily = np.empty(len(days))
    log_daily[0] = rng.normal(0, stationary_sd)
    for i in range(1, len(days)):
        log_daily[i] = rho*log_daily[i-1] + stationary_sd*math.sqrt(1-rho*rho)*rng.normal()
    daily_factor = np.clip(np.exp(log_daily - stationary_sd**2/2), .75, 1.25)

    # Separate service banks; the machine assignment is a scenario, not meter identification.
    sampled = np.zeros((3, nq))
    assignments = []
    for d in days:
        if not workday[day_index[d]]:
            continue
        for channel, supply, begin, end in ((0, "71141180", 390, 870),
                                             (1, "71161914", 390, 870),
                                             (2, "71161914", 900, 1350)):
            for h, offset in enumerate(range(begin, end, 60)):
                index = int(rng.integers(len(blocks[supply])))
                selected = (di == day_index[d]) & (clock >= offset) & (clock < min(offset+60, end))
                count = int(selected.sum())
                sampled[channel, selected] = blocks[supply][index, :count]
                assignments.append((d.isoformat(), ("saw", "planer", "secondary")[channel], h,
                                    supply, index))
    # Energized lines have a scenario idle fraction .40; measured-source zeros are not erased
    # from source tests. They yield zero variable increment here, plus fictional motor baseline.
    saw_duty = (.4+.6*sampled[0]) * primary_run
    planer_duty = (.4+.6*sampled[1]) * primary_run
    secondary_duty = (.25+.75*sampled[2]) * evening_run
    factor = daily_factor[di]
    q = np.zeros((8, nq))
    q[0] = 100*saw_duty*factor
    q[1] = 75*planer_duty*factor
    q[2] = 25*(.6*saw_duty+.4*planer_duty)*factor
    q[3] = 25*secondary_duty*factor

    # Two staggered five-day drying / one-day unloading cycles on elapsed UTC hours.
    # Fans/electrical auxiliaries only: no electric kiln heat is implied.
    elapsed_h = np.arange(nq)/4
    for offset in (0, 72):
        phase = (elapsed_h+offset) % 144
        q[4] += np.where(phase < 120, 6.5*(.85+.15*np.cos(2*np.pi*phase/24)**2), .3)
    q[5] = 4*millwright*(.4+.6*((clock//60) % 3 == 0))
    winter = .5+.5*np.cos(2*np.pi*(di-14)/365.2425)
    q[6] = 2 + 2.5*(primary | evening) + winter + .8*((clock < 480) | (clock >= 1020))

    # Prescribed freshwater demand is batched at 60 L/min by a small intake pump.
    # The cumulative target is met to <60 L at all times, then settled at each year end.
    water = np.zeros(nq*15)
    scales, year_notes = {}, {}
    for year in (2015, 2016, 2017):
        mask = years == year
        q[4, mask] *= ANNUAL_KILN_KWH / (q[4, mask].sum()/4)
        weight = .2*q[4, mask]/q[4, mask].mean() + .8*(saw_duty[mask]+planer_duty[mask]+secondary_duty[mask])
        demand = np.repeat(weight, 15)
        demand *= ANNUAL_RIVER_L / demand.sum()
        deliveries = np.diff(np.r_[0., np.floor(np.cumsum(demand)/60.)])*60.
        deliveries[-1] += ANNUAL_RIVER_L - deliveries.sum()
        minute_indices = np.repeat(mask, 15)
        water[minute_indices] = deliveries
        pump_kwh = pump_minute(ANNUAL_RIVER_L, 0, HEAD_M, EFFICIENCY)["mill_pump_kwh"]
        fixed_kwh = q[4:7, mask].sum()/4 + pump_kwh
        process_kwh = q[:4, mask].sum()/4
        scale = (ANNUAL_KWH-fixed_kwh)/process_kwh
        assert scale > 0
        q[:4, mask] *= scale
        scales[str(year)] = float(scale)
        year_notes[str(year)] = {"staffed_days": int(sum(workday[i] for i,d in enumerate(days) if d.year==year)),
                                 "fixed_kwh_before_production_calibration": float(fixed_kwh),
                                 "production_scale_factor": float(scale)}
    pump = water * 9.80665*HEAD_M/(60000*EFFICIENCY)
    q[7] = pump.reshape(nq, 15).mean(axis=1)
    minute = np.empty((8, nq*15))
    delta = np.zeros(nq*15)
    for c in range(7):
        noise = bounded_innovations(rng, nq)
        difference = (q[c, :, None] * AMPLITUDES[c] * noise).reshape(-1)
        minute[c] = np.repeat(q[c], 15) + difference
        delta += difference
    minute[7] = pump
    total = minute.sum(axis=0)
    meter = np.cumsum(water)/1000
    assert np.all(minute >= 0) and np.all(np.isfinite(total))
    closure = float(np.max(np.abs(minute.reshape(8,nq,15).mean(axis=2)-q)))
    assert closure < 1.e-10

    header = ["interval_start_utc", "interval_start_local", *COMPONENTS, "total_kw", "mill_river_l",
              "mill_meter_m3", "primary_shift", "evening_shift", "staffed_workday"]
    def minute_rows():
        for i in range(nq*15):
            t = start+timedelta(minutes=i)
            l = t.astimezone(ZONE)
            k = i//15
            yield [t.isoformat().replace("+00:00", "Z"), l.isoformat(),
                   *(f"{x:.9f}" for x in minute[:, i]), f"{total[i]:.9f}",
                   f"{water[i]:.9f}", f"{meter[i]:.9f}", int(primary[k]), int(evening[k]), int(staffed[k])]
    gzip_csv(out/"faux-mill-minute-2015-2017.csv.gz", header, minute_rows())
    gzip_csv(out/"faux-mill-quarter-hour-2015-2017.csv.gz",
             ["interval_start_utc", "interval_start_local", *COMPONENTS, "total_kw"],
             ([utc[i].isoformat().replace("+00:00", "Z"), local[i].isoformat(),
               *(f"{x:.9f}" for x in q[:,i]), f"{q[:,i].sum():.9f}"] for i in range(nq)))
    gzip_csv(out/"source-block-assignments.csv.gz",
             ["local_date", "fictional_channel", "hour_within_shift", "source_supply", "sorted_complete_block_index"], assignments)
    with (out/"operating-calendar.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["local_date", "staffed_workday", "holiday", "daily_production_factor"])
        w.writerows((d.isoformat(), int(workday[i]), holidays.get(d, ""), f"{daily_factor[i]:.12f}") for i,d in enumerate(days))
    annual, sensitivity = {}, {}
    for year in (2015,2016,2017):
        mask = np.repeat(years==year, 15)
        vals = total[mask]
        qvals = q[:, years==year].sum(axis=0)
        annual[str(year)] = {**year_notes[str(year)], "minutes": int(mask.sum()),
            "energy_kwh": float(vals.sum()/60), "mean_kw": float(vals.mean()),
            "one_minute_peak_kw": float(vals.max()), "quarter_hour_peak_kw": float(qvals.max()),
            "half_hour_peak_kw": float(vals.reshape(-1,30).mean(axis=1).max()),
            "minimum_kw": float(vals.min()), "river_m3": float(water[mask].sum()/1000),
            "components_kwh": {name: float(minute[j,mask].sum()/60) for j,name in enumerate(COMPONENTS)}}
        assert abs(annual[str(year)]["energy_kwh"]-ANNUAL_KWH)<1.e-7
        # Pump timing is fixed; alter only unobserved within-quarter electrical shapes.
        baseline = total[mask]-delta[mask]
        sensitivity[str(year)] = {str(a): {"one_minute_peak_kw": float((baseline+a*delta[mask]).max()),
                                           "energy_kwh": float((baseline+a*delta[mask]).sum()/60)}
                                  for a in (0., .5, 1., 1.5)}
    validation = {"method": METHOD, "rows": nq*15, "quarter_rows": nq,
                  "max_component_interval_mean_error_kw": closure,
                  "negative_component_values": int(np.count_nonzero(minute<0)),
                  "annual": annual, "minute_amplitude_sensitivity": sensitivity,
                  "sensitivity_interpretation": "Scenario multipliers, not confidence limits; identical 15-minute means. Pump pulses fixed.",
                  "source_reconstruction": "Separate TraceGAN experiment; these fictional intervals are not original measured intervals."}
    json_write(out/"generation-validation.json", validation)
    source_files = [HERE/"Data/Maderera San Cristobal/quarter-hour-readings.csv",
                    HERE/"Data/Pan Pac Whirinaki/grid-offtake-2015-2017.csv", ROOT/"Design/Synthoria Home Inputs.xlsx"]
    code_files = [Path(__file__), HERE/"load_evidence.py", HERE/"river_intake.py", HERE/"Validation/review_evidence.py"]
    manifest = {"method": METHOD, "seed": SEED, "timezone": "America/Vancouver",
        "interval_semantics": "One-minute mean active power, left-closed/right-open; timestamp is interval start.",
        "boundary": {"customer": "SYN-MILL01", "feeder": "F1", "net_import_kw": "total_kw", "pump_included_once": True,
                     "onsite_generation": "None assumed", "kiln_heat": "thermal fuel not simulated"},
        "runtime": {"python": platform.python_version(), "numpy": np.__version__},
        "assumptions": {"nominal_board_feet_per_year": 4000000, "kwh_per_mfbm":112.90,
                        "annual_site_kwh":ANNUAL_KWH, "annual_kiln_kwh":ANNUAL_KILN_KWH,
                        "annual_river_l":ANNUAL_RIVER_L, "pump_head_m":HEAD_M, "pump_efficiency":EFFICIENCY,
                        "pump_delivery_l_per_minute":60, "within_quarter_ar1":.65,
                        "within_quarter_amplitudes":dict(zip(COMPONENTS[:7], AMPLITUDES.tolist())),
                        "daily_log_stationary_sd":stationary_sd, "daily_factor_bounds":[.75,1.25],
                        "source_duty_transform":"saw/planer .4+.6*x; secondary .25+.75*x; all off during breaks/outside schedule",
                        "source_meter_machine_assignment":"scenario only; no identified source machines",
                        "breaks_local":{"primary":["09:30–09:45","12:00–12:30"],"evening":["18:30–19:00","21:00–21:15"]}},
        "calibration_scales":scales, "evidence": evidence, "roster": roster,
        "input_sha256": {str(p.relative_to(ROOT)):sha(p) for p in source_files},
        "code_sha256": {str(p.relative_to(ROOT)):sha(p) for p in code_files},
        "outputs": {p.name:sha(p) for p in sorted(out.iterdir()) if p.is_file() and p.name not in ("manifest.json", "profile-overview.png")}}
    json_write(out/"manifest.json", manifest)
    print(json.dumps(validation, indent=2))
    return validation, minute, total, local


def make_figure(out, minute, total, local):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family":"Times New Roman", "font.size":10})
    fig, axes = plt.subplots(2,1,figsize=(11,6),layout="constrained")
    # Representative complete Monday–Sunday, local clock remains standard time.
    first = next(i for i,t in enumerate(local) if t.isoformat()=="2015-02-16T00:00:00-08:00")*15
    last = first+7*1440
    x = np.arange(last-first)/1440
    groups = [minute[0,first:last]+minute[1,first:last]+minute[2,first:last], minute[3,first:last],
              minute[4,first:last], minute[5,first:last]+minute[6,first:last]+minute[7,first:last]]
    axes[0].stackplot(x,*groups,labels=["Saw, planer and conveyors", "Evening processing", "Kilns", "Other site loads and intake pump"],
                      colors=["#2166ac","#a6cee3","#e6ab02","#777777"])
    axes[0].set(xlabel="Days from Monday 16 February 2015 (America/Vancouver)",ylabel="One-minute mean power (kW)",
                title="Faux Mill: simulated operation and continuous drying")
    axes[0].legend(loc="upper right",fontsize=8,ncol=2)
    held = np.repeat(total.reshape(-1,15).mean(axis=1),15)
    p = np.linspace(0,100,len(total))
    axes[1].plot(p,np.sort(total)[::-1],label="Simulated minute averages",color="#2166ac")
    axes[1].plot(p,np.sort(held)[::-1],label="15-minute means held constant",color="#cc4c02",linestyle="--")
    axes[1].set(xlabel="Percentage of 2015–2017 minutes equalled or exceeded",ylabel="Mean power (kW)",
                title="Load duration: minute peaks depend on assumed fluctuations")
    axes[1].legend(fontsize=8)
    fig.savefig(out/"profile-overview.png",dpi=180)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=HERE/"Generated")
    parser.add_argument("--figure", action="store_true", help="Also create the optional scientific figure (matplotlib).")
    args = parser.parse_args()
    validation, minute, total, local = generate(args.output_dir)
    if args.figure:
        make_figure(args.output_dir,minute,total,local)


if __name__ == "__main__":
    main()
