"""Generate interval-energy-guided household power traces."""
import argparse
import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

APPLIANCES = ("fridge", "washer", "dryer", "dishwasher")
HVAC = {"heating", "cooling", "heat-pump"}
CHANNELS = (*APPLIANCES, "heating", "pv", "cooling", "heat-pump", "wall-oven", "kettle")
ALIASES = dict(zip(("frdg", "cwsh", "dryr", "dwsh"), APPLIANCES))
ALIASES.update({"oven": "wall-oven", "wall oven": "wall-oven", "heat pump": "heat-pump", "refrigerator": "fridge", "washing machine": "washer",
                "clothes washer": "washer", "clothes dryer": "dryer"})
DEFAULT_BANK = Path("new-bank.npz")


def timestamps(frame):
    if {"date", "hour"} <= set(frame):
        hour = pd.to_numeric(frame.hour)
        if not (hour.between(0, 24) & (hour % 1 == 0)).all():
            raise ValueError("Invalid HUE hour")
        times = pd.to_datetime(frame.date, format="%Y-%m-%d") + pd.to_timedelta(hour, unit="h")
    elif "timestamp" in frame:
        times = pd.to_datetime(frame.timestamp, format="ISO8601", utc=True)
    else:
        raise ValueError("Expected timestamp or HUE date and hour columns")
    return times


def read_guide(path, stamp):
    frame = pd.read_csv(path)
    if "energy_kWh" not in frame:
        raise ValueError("Expected interval energy in the energy_kWh column")
    hue = {"date", "hour"} <= set(frame)
    times = timestamps(frame)
    gaps = times.diff().iloc[1:].dt.total_seconds().to_numpy()
    if times.isna().any() or not len(gaps) or gaps[0] < 1 or gaps[0] % 1 or not np.all(gaps == gaps[0]):
        raise ValueError("Need consecutive, regularly spaced timestamps to infer interval energy coverage")
    cadence = int(gaps[0])
    energy = pd.to_numeric(frame.energy_kWh).to_numpy(float)
    if not np.isfinite(energy).all() or (energy < 0).any():
        raise ValueError("Interval consumption must be finite and nonnegative")
    end_label = stamp == "end" or (stamp == "auto" and hue)
    start = times.iloc[0] - pd.Timedelta(seconds=cadence if end_label else 0)
    return start, cadence, energy


def weather_series(path, start, total, utc_offset):
    frame = pd.read_csv(path)
    if "temperature" not in frame:
        raise ValueError("Weather CSV needs a temperature column in degrees Celsius")
    times = timestamps(frame)
    if times.dt.tz is None:
        times = (times - pd.Timedelta(hours=utc_offset)).dt.tz_localize("UTC")
    seconds = (times - start).dt.total_seconds().to_numpy()
    values = pd.to_numeric(frame.temperature, errors="coerce").to_numpy(float)
    valid = np.isfinite(values)
    seconds, values = seconds[valid], values[valid]
    if len(seconds) < 2 or not np.all(np.diff(seconds) > 0):
        raise ValueError("Weather observations need increasing, distinct timestamps")
    cadence = np.median(np.diff(seconds))
    near = seconds[(seconds >= -cadence*3) & (seconds <= total+cadence*3)]
    if (not len(near) or near[0] > cadence or near[-1] < total-cadence
            or np.any(np.diff(near) > 3*cadence)):
        raise ValueError("Weather coverage is insufficient for the guide period")
    return seconds, values


def sunlight(start, ticks, latitude, longitude):
    # Positive sine of solar elevation, with a seasonal solar declination.
    dates = start + pd.to_timedelta(ticks, unit="s")
    declination = np.deg2rad(23.44)*np.sin(2*np.pi*(dates.day_of_year.to_numpy()-81)/365.2425)
    utc_hours = dates.hour.to_numpy() + dates.minute.to_numpy()/60 + dates.second.to_numpy()/3600
    angle = np.deg2rad(15*(utc_hours-12) + longitude)
    lat = np.deg2rad(latitude)
    return np.maximum(0, np.sin(lat)*np.sin(declination) + np.cos(lat)*np.cos(declination)*np.cos(angle))


def seasonal_cover(value):
    """Accept one cover fraction or local winter, spring, summer, fall fractions."""
    try:
        levels = tuple(float(part) for part in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Expected numeric cloud fractions") from exc
    if len(levels) not in (1, 4) or not all(0 <= level <= 1 for level in levels):
        raise argparse.ArgumentTypeError("Supply one or four cloud fractions between 0 and 1")
    return levels * 4 if len(levels) == 1 else levels


def cloud_transmission(ticks, start, args, rng, previous):
    # Daily processing blocks align with the five-minute cloud knots.
    knots = np.arange(0, len(ticks)+300, 300)
    dates = start + pd.to_timedelta(ticks[0]+knots, unit="s")
    phase = ((dates.day_of_year.to_numpy()-15)/365.2425 + (0.5 if args.latitude < 0 else 0)) % 1
    cover = np.interp(phase, [0, .25, .5, .75, 1],
                      [*args.seasonal_cloud_cover, args.seasonal_cloud_cover[0]])
    winter = np.maximum(0, np.cos(2*np.pi*phase))
    cover += (1-cover)*cover*args.winter_cloud_boost*abs(np.sin(np.deg2rad(args.latitude)))*winter
    levels = np.empty(len(knots))
    levels[0] = previous
    draws = rng.random((len(knots)-1, 2))
    for j, (arrival, opacity) in enumerate(draws, 1):
        target = .35+.62*opacity if arrival < cover[j] else 0
        levels[j] = .55*levels[j-1]+.45*target
    transmission = 1-np.interp(ticks-ticks[0], knots, levels)
    noise = rng.normal(0, args.pv_noise_sd, len(ticks))
    return np.clip(transmission*(1+noise), 0, 1), levels[-1]


def cycle_waveform(model, rng):
    episode = rng.integers(len(model["episodes"]))
    phases = model["episodes"][episode]
    if "oven_thermostats" in model:
        duration = sum(seconds for seconds, _ in phases)
        library = model["oven_thermostats"]
        nearby = sorted(library, key=lambda v: abs(v["duration"]-duration))[:5]
        nearby = [v for v in nearby if abs(v["duration"]-duration) <= .15*duration]
        if not nearby:
            return np.repeat([w for _, w in phases], [sec for sec, _ in phases])
        if "extended_session_min_s" in model and duration >= model["extended_session_min_s"]:
            # Prefer the matching-length regime and retain its full gap distribution.
            donor = nearby[0]
            pairs = donor["pairs"]
            # Reorder contiguous blocks within each quarter to retain local cadence
            # and the progression of activity over an extended recording.
            blocks = [pairs[i:i+8] for i in range(0, len(pairs), 8)]
            sequence = [donor["lead_w"]]
            for quarter in np.array_split(np.arange(len(blocks)), 4):
                for index in rng.permutation(quarter):
                    sequence.extend(blocks[index])
            sequence.append(donor["tail_w"])
            return np.repeat(np.concatenate(sequence), 60)[:duration]
        donor = nearby[rng.integers(len(nearby))]
        lead = np.repeat(donor["lead_w"], 60)
        tail = np.repeat(donor["tail_w"], 60)
        # Scale the maintenance window to the sampled session length.
        # Keep the preheat, individual on/off widths, and cooldown on the native minute grid.
        end = max(len(lead), duration-len(tail))
        pieces = [lead]
        pos = len(lead)
        pairs = donor["pairs"]
        if model.get("rapid_maintenance"):
            # Select the short-cycle mode using calibration sessions of comparable length.
            local_pairs = [pair for item in library if abs(item["duration"]-duration) <= .15*duration
                           for pair in item["pairs"]]
            typical_period = np.median([len(pair) for pair in local_pairs])
            if len({item["duration"] for item in nearby}) >= 2:
                # Prefer the locally typical cadence. Always selecting the fastest
                # pairs can create excessive starts over a long cooking program.
                distance = min(abs(len(pair)-typical_period) for pair in local_pairs)
                pairs = [pair for pair in local_pairs if abs(len(pair)-typical_period) == distance]
        while pos < end:
            pair = pairs[rng.integers(len(pairs))]
            pulse = np.repeat(pair, 60)[:end-pos]
            pieces.append(pulse)
            pos += len(pulse)
        pieces.append(tail)
        return np.concatenate(pieces)[:duration]
    heater = model["heater_programs"][episode] if "heater_programs" in model else model.get("heater_cycle")
    if heater:
        duration = sum(seconds for seconds, _ in phases)
        warm = min(duration, int(rng.choice(heater["warmups"])))
        tail = min(duration-warm, int(rng.choice(heater["tails"])))
        wave = np.full(duration, heater["base_w"])
        wave[:warm] = heater["hot_w"]
        pos = warm
        while pos < duration-tail:
            gap, pulse = heater["pairs"][rng.integers(len(heater["pairs"]))]
            pos += gap
            wave[pos:min(pos+pulse, duration-tail)] = heater["hot_w"]
            pos += pulse
        return wave
    pieces = []
    for seconds, watts in phases:
        length = max(1, round(seconds * rng.uniform(.90, 1.10)))
        pieces.append(np.full(length, watts))
    return np.concatenate(pieces)


def laundry_starts(weeks, start, total, seed, utc_offset, routine="profile"):
    """Resample paired local-calendar weeks, preserving inter-appliance timing."""
    local = start + pd.Timedelta(hours=utc_offset)
    monday = local.normalize() - pd.Timedelta(days=local.weekday())
    offset = int((monday-local).total_seconds())
    rng = np.random.default_rng([seed, 3917])
    planned = {"washer": [], "dryer": []}
    while offset < total:
        week = weeks[rng.integers(len(weeks))]
        if routine=="activity":
            # Resample intact washer/dryer day plans by weekday/weekend class.
            week={name:[] for name in planned}
            for target in range(7):
                donor=weeks[rng.integers(len(weeks))]
                day=int(rng.integers(0,5) if target<5 else rng.integers(5,7))
                for name in planned:
                    week[name].extend(t+(target-day)*86400 for t in donor[name] if t//86400==day)
        for name in planned:
            planned[name].extend(offset+t for t in week[name] if 0 <= offset+t < total)
        offset += 7*86400
    return planned


def oven_day_starts(model, start, total, seed, utc_offset):
    """Draw a weekly active-day pattern and sample starts for each occupied day."""
    local = start + pd.Timedelta(hours=utc_offset)
    monday = local.normalize() - pd.Timedelta(days=local.weekday())
    offset = int((monday-local).total_seconds())
    rng = np.random.default_rng([seed, 9731])
    starts = []
    while offset < total:
        active_days = model["weekdays"][rng.integers(len(model["weekdays"]))]
        for weekday in active_days:
            times = model["active_days"][rng.integers(len(model["active_days"]))]
            day_start = offset + weekday*86400
            starts.extend(day_start+t for t in times if 0 <= day_start+t < total)
        offset += 604800
    return starts


def raw_blocks(bank, names, seed, total, cadence, budget, weather, start, args, interrupted):
    # Carry each waveform and the following idle period across processing blocks.
    rngs = [np.random.default_rng([seed, CHANNELS.index(n)]) for n in names]
    gaps = {"fridge": (0, 900), "washer": (43200, 172800),
            "dryer": (43200, 172800), "dishwasher": (43200, 129600)}
    cycles = getattr(args, "cycles", {})
    for name, model in cycles.items():
        gaps[name] = model["gap_seconds"]
    idle = [int(r.integers(0, gaps.get(n, (0, 1))[1])) for r, n in zip(rngs, names)]
    plans = {}
    if getattr(args, "laundry_weeks", None) and getattr(args,"routine","profile")!="idle":
        plans = laundry_starts(args.laundry_weeks, start, total, seed, args.utc_offset,getattr(args,"routine","profile"))
    oven_gaps = cycles.get("wall-oven", {}).get("start_gaps_seconds")
    day_model = cycles.get("wall-oven", {}).get("day_schedule")
    if "wall-oven" in names and day_model is not None:
        plans["wall-oven"] = oven_day_starts(day_model, start, total, seed, args.utc_offset)
    elif "wall-oven" in names and oven_gaps is not None:
        intervals = np.asarray(oven_gaps, dtype=int)
        if intervals.ndim != 1 or not len(intervals) or np.any(intervals <= 0):
            raise ValueError("Oven start gaps must be positive seconds")
        schedule_rng = np.random.default_rng([seed, 6209])
        # At an arbitrary simulation start, longer gaps are encountered more often.
        crossing = schedule_rng.choice(intervals, p=intervals/intervals.sum())
        next_start = int(schedule_rng.integers(crossing))
        plans["wall-oven"] = []
        while next_start < total:
            plans["wall-oven"].append(next_start)
            next_start += int(schedule_rng.choice(intervals))
    cursors = dict.fromkeys(plans, 0)
    waves = [np.empty(0) for _ in names]
    cloud_rng = np.random.default_rng([seed, 7321])
    last_cloud = 0.0
    thermal = getattr(args, "thermal", None)
    indoor = args.setpoint_c if thermal else None
    mode = "idle"
    audit = getattr(args,"event_audit",None)
    for offset in range(0, total, 86400):
        block = np.zeros((min(86400, total-offset), len(names)))
        ticks = offset + np.arange(len(block))
        indices = ticks // cadence
        if (HVAC | {"pv"}).intersection(names):
            sun = sunlight(start, ticks, args.latitude, args.longitude)
        if "pv" in names:
            transmission, last_cloud = cloud_transmission(ticks, start, args, cloud_rng, last_cloud)
            pv = args.pv_kw * 1000 * sun * transmission
            block[:, names.index("pv")] = pv
            np.add.at(budget, indices, pv)
            if audit:
                audit.begin("pv",offset,pv)
                audit.segment("pv",offset,pv,len(pv),True)
        # Allocate the available energy to complete waveform prefixes in a stable order.
        order=[n for n in CHANNELS if n in names and n!="pv"]
        if getattr(args,"priority","fixed")=="rotating":
            rotation=(seed+offset//86400)%len(order) if order else 0
            order=order[rotation:]+order[:rotation]
        for name in order:
            if name not in names or name == "pv":
                continue
            j = names.index(name)
            rng = rngs[j]
            dynamic = thermal and name == "heat-pump"
            if name in HVAC:
                outside = np.interp(ticks, *weather)
                loss = args.heat_loss_w_per_c * (args.setpoint_c-outside) - 250*sun
                rated = args.heater_w
                if name in ("cooling", "heat-pump"):
                    cooling_load = args.heat_loss_w_per_c * (outside-args.cooling_setpoint_c) + 250*sun
                    use_cooling = (name == "cooling") | (cooling_load > 0)
                    loss = np.where(use_cooling, cooling_load, loss)
                    rated = np.where(use_cooling, args.cooler_w, rated)
                duty = np.clip(loss / rated, 0, 1)
                hvac = rated * ((ticks % 900) < 900*duty)

            pos = 0
            while pos < len(block):
                ix = indices[pos]
                span = min(len(block)-pos, (ix+1)*cadence-ticks[pos])
                if name in HVAC:
                    if dynamic:
                        size = min(span, 60 - ticks[pos] % 60)
                        ambient = outside[pos]
                        band = thermal["half_band_c"]
                        if mode in ("pump", "gas") and indoor >= args.setpoint_c + band:
                            mode = "idle"
                        if mode == "cool" and indoor <= args.cooling_setpoint_c - band:
                            mode = "idle"
                        if mode == "idle" and indoor <= args.setpoint_c - band:
                            gas_share = np.interp(ambient, thermal["temperature_c"], thermal["gas_share"])
                            mode = "gas" if rng.random() < gas_share else "pump"
                        elif mode == "idle" and indoor >= args.cooling_setpoint_c + band:
                            mode = "cool"
                        power = {"pump": thermal["on_w"], "cool": args.cooler_w}.get(mode, thermal["standby_w"])
                        segment = np.full(size, power)
                    else:
                        segment = hvac[pos:pos+span]
                        size = span
                elif name in plans and not len(waves[j]) and (
                        cursors[name] == len(plans[name]) or ticks[pos] < plans[name][cursors[name]]):
                    upcoming = plans[name][cursors[name]] if cursors[name] < len(plans[name]) else total
                    pos += min(upcoming-ticks[pos], len(block)-pos)
                    continue
                elif name not in plans and idle[j]:
                    size = min(idle[j], len(block)-pos)
                    idle[j] -= size
                    pos += size
                    continue
                else:
                    if not len(waves[j]):
                        if name in plans:
                            cursors[name] += 1
                        if name in cycles:
                            waves[j] = cycle_waveform(cycles[name], rng) * args.scales.get(name, 1.)
                        else:
                            waves[j] = bank[name][rng.integers(len(bank[name]))]
                        if audit:
                            audit.begin(name,int(ticks[pos]),waves[j])
                        if name == "dryer" and getattr(args, "dryer_audit", None) is not None:
                            visible = waves[j][:total-ticks[pos]]
                            args.dryer_audit.append([int(ticks[pos]), float(visible.sum())/3600000, 0.0])
                    size = min(len(waves[j]), span)
                    segment = waves[j][:size]
                    waves[j] = waves[j][size:]
                    if not len(waves[j]):
                        idle[j] = int(rng.integers(*gaps[name]))
                cumulative = np.cumsum(segment, dtype=float)
                keep = np.searchsorted(cumulative, budget[ix]+1e-8, side="right")
                block[pos:pos+keep, j] = segment[:keep]
                if keep:
                    budget[ix] = max(0, budget[ix]-cumulative[keep-1])
                if audit:
                    if name in HVAC:
                        audit.begin(name,int(ticks[pos]),segment)
                    audit.segment(name,int(ticks[pos]),segment,int(keep),name in HVAC or not len(waves[j]))
                if name == "dryer" and getattr(args, "dryer_audit", None) is not None:
                    args.dryer_audit[-1][2] += float(segment[:keep].sum())/3600000
                if dynamic:
                    delivery = {"gas": 1., "pump": keep/size, "cool": -keep/size}.get(mode, 0.)
                    indoor += size * (ambient + thermal["passive_gain_c"] - indoor +
                                      delivery * thermal["active_lift_c"]) / thermal["time_constant_s"]
                if keep < size:
                    interrupted.add(int(ix))
                    if getattr(args, "lost_seconds", None) is not None:
                        args.lost_seconds[name] += int(np.count_nonzero(segment[keep:]))
                        if name not in HVAC:
                            args.lost_seconds[name] += int(np.count_nonzero(waves[j]))
                    if name not in HVAC and len(waves[j]):
                        waves[j] = np.empty(0)
                        idle[j] = int(rng.integers(*gaps[name]))
                pos += size
        yield offset, block
    if audit:
        for name,times in plans.items():
            if name in names:
                for proposed in times[cursors[name]:]:
                    audit.withhold(name,proposed)


def generate(args):
    args.cycles = {"wall-oven": {"gap_seconds": [43200, 172800],
                               "episodes": [[[480, 3000]] + [[180, 20], [90, 3000]] * 5]}}
    args.thermal = None
    if args.profile:
        profile = json.loads(args.profile.read_text())
        args.laundry_weeks = profile.get("laundry_weeks")
        args.thermal = profile.get("heat_pump")
        args.cycles.update(profile.get("cycles", {}))
        if not args.appliances:
            args.appliances = ";".join(profile["appliances"])
    if args.feeling_lucky and not args.appliances:
        args.appliances="fridge"
    if not args.appliances:
        raise ValueError("Supply --appliances or a household --profile")
    names = [ALIASES.get(s.strip().lower(), s.strip().lower()) for s in args.appliances.split(";")]
    if len(set(names)) != len(names) or any(n not in CHANNELS for n in names):
        raise ValueError("Select distinct appliances from " + ", ".join(CHANNELS))
    if args.routine=="activity" and not getattr(args,"laundry_weeks",None):
        raise ValueError("Activity schedule needs a profile with fitted laundry weeks")
    if "kettle" in names and "kettle" not in args.cycles:
        raise ValueError("Kettle requires a calibrated cycle profile")
    scales = {}
    for entry in args.appliance_scale:
        raw_name, separator, raw_factor = entry.partition("=")
        key = raw_name.strip().lower()
        name = ALIASES.get(key, key)
        if not separator or name not in names or (name not in APPLIANCES and name not in args.cycles) or name in scales:
            raise ValueError("Specify each selected waveform appliance once as --appliance-scale NAME=FACTOR")
        factor = float(raw_factor)
        if not np.isfinite(factor) or factor <= 0:
            raise ValueError("Appliance scale must be finite and positive")
        scales[name] = factor
    args.scales = scales
    step = args.step_seconds
    if not 1 <= step <= 600 or args.seed < 0:
        raise ValueError("Use 1–600 seconds and a nonnegative seed")
    if args.feeling_lucky:
        start = pd.Timestamp(args.start or "2024-01-01")
        if start.tzinfo:
            start = start.tz_convert("UTC")
        total = args.duration_seconds if args.duration_seconds is not None else 86400
        if total < 1:
            raise ValueError("Duration must be positive")
        cadence = total
        energy = np.array([np.inf])
    else:
        if args.start is not None or args.duration_seconds is not None:
            raise ValueError("Start and duration come from the utility CSV in guided mode")
        start, cadence, energy = read_guide(args.utility_csv, args.timestamp_position)
        total = cadence * len(energy)
    if not (-90 <= args.latitude <= 90 and -180 <= args.longitude <= 180
            and -14 <= args.utc_offset <= 14 and args.heater_w > 0 and args.pv_kw > 0
            and args.heat_loss_w_per_c > 0 and np.isfinite(args.setpoint_c)):
        raise ValueError("Invalid location or thermal/PV parameters")
    if not (np.isfinite(args.cooling_setpoint_c) and np.isfinite(args.cooler_w) and args.cooler_w > 0
            and 0 <= args.winter_cloud_boost <= 1 and np.isfinite(args.pv_noise_sd) and args.pv_noise_sd >= 0):
        raise ValueError("Invalid cooling or cloud parameters")
    if ("heat-pump" in names or {"heating", "cooling"} <= set(names)) and args.setpoint_c >= args.cooling_setpoint_c:
        raise ValueError("Heating setpoint must be below cooling setpoint")
    utc = start if start.tzinfo else (start-pd.Timedelta(hours=args.utc_offset)).tz_localize("UTC")
    weather = weather_series(args.weather_csv, utc, total, args.utc_offset) if args.weather_csv else None
    if args.feeling_lucky and weather is None:
        weather = ([0,total],[args.outside_c,args.outside_c])
    if HVAC.intersection(names) and weather is None:
        raise ValueError("Heating and cooling require --weather-csv")
    bank = {}
    if (set(names) - args.cycles.keys()).intersection(APPLIANCES):
        if not args.waveforms.is_file():
            raise ValueError("Supply a TraceGAN2 waveform bank with --waveforms.")
        with np.load(args.waveforms, allow_pickle=False) as data:
            requested = [n for n in names if n in APPLIANCES and n not in args.cycles]
            if "offsets" in data or "format_version" in data:
                from .cycle_bank import load_cycle_bank
                bank = load_cycle_bank(data, requested, APPLIANCES, scales)
            else:
                watts = data["watts"][:, 0]
                bank = {n: np.maximum(watts[data["labels"] == APPLIANCES.index(n)], 0)
                        for n in names if n in APPLIANCES and n not in args.cycles}
                for name in bank.keys() & scales.keys():
                    factor = scales[name]
                    bank[name] = bank[name].astype(float) * factor
                if any(x.ndim != 2 or not x.size or not np.isfinite(x).all() for x in bank.values()):
                    raise ValueError("Invalid appliance waveform bank")
    out = args.output.with_suffix(".csv")
    pdf = out.with_suffix(".pdf")
    if any(p and p.resolve() in (out.resolve(), pdf.resolve()) for p in (args.utility_csv, args.weather_csv, args.waveforms)):
        raise ValueError("Choose an output distinct from the utility input")
    if args.dryer_audit_csv:
        protected = (out, pdf, args.utility_csv, args.weather_csv, args.waveforms, args.profile)
        if any(path and path.resolve() == args.dryer_audit_csv.resolve() for path in protected):
            raise ValueError("Choose a separate dryer audit CSV")
        args.dryer_audit_csv.parent.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    cols = ["mains", *names, "background"]
    with TemporaryDirectory(dir=out.parent) as tmp:
        csv = Path(tmp)/"power.csv"
        budget = energy * 3600000
        interrupted = set()
        def scheduled(remaining):
            return raw_blocks(bank, names, args.seed, total, cadence, remaining,
                              weather, utc, args, interrupted)
        remaining = budget.copy()
        phase = np.random.default_rng([args.seed,951]).uniform(0,2*np.pi,2)
        def weights(t):
            if args.background == "constant" or (args.background=="auto" and not args.feeling_lucky):
                return np.ones(len(t))
            return 1 + .35*np.cos(t*2*np.pi/86400+phase[0]) + .15*np.sin(t*2*np.pi/3700+phase[1])
        if not args.feeling_lucky:
            weight_sum=np.zeros(len(energy))
            for offset,block in scheduled(remaining):
                ticks=offset+np.arange(len(block))
                np.add.at(weight_sum,ticks//cadence,weights(ticks))
            background=remaining/weight_sum
        else:
            background=np.array([args.background_w])
        carry = np.empty((0, len(cols)))
        written = 0
        maxima = np.zeros(len(cols))
        minima = np.zeros(len(cols))
        from .events import EventAudit
        ledger=Path(tmp)/"events.csv"
        args.event_audit=EventAudit(ledger if args.event_ledger else None,cadence,total)
        args.lost_seconds = Counter()
        args.dryer_audit = [] if args.dryer_audit_csv else None
        for offset, block in scheduled(budget.copy()):
            idx = (offset + np.arange(len(block))) // cadence
            net = block.sum(axis=1)
            if "pv" in names:
                net -= 2 * block[:, names.index("pv")]
            bg=background[idx]*weights(offset+np.arange(len(block)))
            values = np.vstack((carry, np.column_stack((net+bg, block,bg))))
            full = len(values)//step*step
            rows = values[:full].reshape(-1, step, len(cols)).mean(axis=1)
            carry = values[full:].copy()
            if offset+len(block) == total and len(carry):
                rows = np.vstack((rows, carry.mean(axis=0)))
            if len(rows):
                minima = np.minimum(minima, rows.min(axis=0))
                maxima = np.maximum(maxima, rows.max(axis=0))
                frame = pd.DataFrame(rows, columns=cols)
                frame.insert(0, "timestamp", pd.date_range(start+pd.Timedelta(seconds=written*step),
                             periods=len(rows), freq=pd.Timedelta(seconds=step)))
                frame.to_csv(csv, mode="a", header=written==0, index=False)
                written += len(rows)
        report = Path(tmp)/"power.pdf"
        plot_histograms(csv, report, cols, minima, maxima, step, total)
        from .exports import describe_run, digest, trace_pdf, write_hdf
        traces=Path(tmp)/"traces.pdf"
        trace_pdf(csv,traces,cols,written,step)
        files={csv:out,report:pdf,traces:out.with_suffix(".traces.pdf")}
        accounting=args.event_audit.close()
        if args.event_ledger:
            files[ledger]=out.with_suffix(".events.csv")
        if args.hdf5:
            hdf=Path(tmp)/"house.h5"
            write_hdf(csv,hdf,cols,step,args.utc_offset)
            files[hdf]=out.with_suffix(".h5")
        if args.dryer_audit_csv:
            audit_path=Path(tmp)/"dryer-audit.csv"
            pd.DataFrame(args.dryer_audit, columns=["start_second","scheduled_kWh","delivered_kWh"]).to_csv(audit_path,index=False)
            if args.dryer_audit_csv.resolve() in {dest.resolve() for dest in files.values()} | {out.with_suffix(".manifest.json").resolve()}:
                raise ValueError("Dryer audit destination collides with an output")
            files[audit_path]=args.dryer_audit_csv
        manifest=out.with_suffix(".manifest.json")
        inputs=[args.utility_csv,args.weather_csv,args.profile,args.waveforms]
        if any(p and p.resolve() in {v.resolve() for v in [*files.values(),manifest]} for p in inputs):
            raise ValueError("Output collides with input")
        meta=dict(schema_version=2,mode="synthetic scenario" if args.feeling_lucky else "meter-guided synthetic",
                  channels=cols,unit="W",pv_sign="positive generation subtracted from mains",
                  background_role="synthetic unassigned demand",native_seconds=1,export_seconds=step,
                  start=str(start),end_exclusive=str(start+pd.Timedelta(seconds=total)),timestamp_convention="interval start",
                  guide_seconds=None if args.feeling_lucky else cadence,terminal_seconds=total%step or step,
                  weather="station" if args.weather_csv else ("assumed constant" if HVAC.intersection(names) else "unused"),
                  event_summary=accounting,curtailed_intervals=len(interrupted),lost_nonzero_seconds=dict(args.lost_seconds),
                  input_sha256={p.name:digest(p) for p in inputs if p and p.is_file()},
                  code_sha256=digest(Path(__file__)),output_sha256={v.name:digest(k) for k,v in files.items()})
        staged=Path(tmp)/"manifest.json"
        meta.update(describe_run(args,names,bank,start,total,None if args.feeling_lucky else cadence,meta["weather"]))
        from .replay import recipe_hash
        meta["randomness"]={
            "master_seed":args.seed,"numpy_bit_generator":type(np.random.default_rng(args.seed).bit_generator).__name__,
            "seed_sequence":"[master_seed, stream_id]",
            "appliance_stream_ids":{n:CHANNELS.index(n) for n in names},
            "auxiliary_stream_ids":{"background":951,"clouds":7321,"laundry":3917,
                                    "oven_day":9731,"oven_gap":6209}}
        meta["generation_config"]=args.input_options.copy()
        meta["generation_config"].pop("output")
        meta["recipe_sha256"]=recipe_hash(meta["generation_config"])
        meta["csv_sha256"]=digest(csv)
        meta["replay_csv_match"]=(meta["csv_sha256"]==args.expected_csv if args.expected_csv else None)
        if meta["replay_csv_match"] is False:
            print("Replay differs from the original CSV; check software versions and input hashes.")
        elif meta["replay_csv_match"] is True:
            print("Replay CSV matches the original SHA-256.")
        staged.write_text(json.dumps(meta,indent=2,allow_nan=False)+"\n")
        for src,dest in files.items():
            src.replace(dest)
        staged.replace(manifest)
    print(f"Wrote {written} rows at {step} s to {out} and {pdf}.")
    print(f"Run metadata: {manifest}")
    print("Curtailed scheduled nonzero seconds by appliance:", dict(args.lost_seconds))
    print(f"Curtailed appliance runtime in {len(interrupted)} of {len(energy)} utility intervals.")


def plot_histograms(csv, report, cols, minima, maxima, step, total):
    import matplotlib as mpl
    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.figure import Figure
    bins = [np.linspace(lo, max(lo+1, hi), 61) for lo, hi in zip(minima, maxima)]
    counts = np.zeros((len(cols), 60))
    remaining = total
    for chunk in pd.read_csv(csv, usecols=cols, chunksize=86400, float_precision="round_trip"):
        durations = np.full(len(chunk), step)
        durations[-1] = min(step, remaining-(len(chunk)-1)*step)
        remaining -= durations.sum()
        for j, col in enumerate(cols):
            counts[j] += np.histogram(chunk[col], bins[j], weights=durations)[0]
    with mpl.rc_context({"font.family": ["Times New Roman", "serif"], "pdf.fonttype": 42}), PdfPages(report,metadata={"CreationDate":None,"ModDate":None}) as pages:
        for col, edges, count in zip(cols, bins, counts):
            fig = Figure(figsize=(8, 5), layout="constrained")
            ax = fig.subplots()
            ax.stairs(100*count/total, edges, fill=True)
            ax.set(title=f"{col.capitalize()} power distribution", xlabel="Mean power (W)",
                   ylabel="Share of recording time per bin (%)")
            pages.savefig(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--utility-csv",type=Path)
    mode.add_argument("--feeling-lucky",action="store_true")
    parser.add_argument("--start")
    parser.add_argument("--duration-seconds",type=int)
    parser.add_argument("--background",choices=["auto","constant","varying"],default="auto")
    parser.add_argument("--background-w",type=float,default=220)
    parser.add_argument("--outside-c",type=float,default=12)
    parser.add_argument("--hdf5",action="store_true")
    parser.add_argument("--event-ledger",action="store_true")
    parser.add_argument("--routine",choices=["profile","idle","activity"],default="profile")
    parser.add_argument("--priority",choices=["fixed","rotating"],default="fixed")
    parser.add_argument("--appliances")
    parser.add_argument("--dryer-audit-csv", type=Path)
    parser.add_argument("--profile", type=Path, help="Calibrated household equipment JSON")
    parser.add_argument("--appliance-scale", action="append", default=[], metavar="NAME=FACTOR",
                        help="Fixed whole-run waveform power multiplier; repeat for other appliances.")
    parser.add_argument("--step-seconds", type=int, default=60)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--timestamp-position", choices=("auto", "start", "end"), default="auto")
    parser.add_argument("--waveforms", type=Path, default=DEFAULT_BANK)
    parser.add_argument("--weather-csv", type=Path)
    parser.add_argument("--latitude", type=float, default=49.2)
    parser.add_argument("--longitude", type=float, default=-123.2)
    parser.add_argument("--utc-offset", type=float, default=-8, help="UTC offset for naive HUE date/hour")
    parser.add_argument("--heating-setpoint-c", "--setpoint-c", dest="setpoint_c", type=float, default=20)
    parser.add_argument("--cooling-setpoint-c", type=float, default=24)
    parser.add_argument("--cooler-w", type=float, default=2500)
    parser.add_argument("--seasonal-cloud-cover", type=seasonal_cover, default=seasonal_cover("0.5"),
                        help="One fraction or local winter,spring,summer,fall fractions (0–1)")
    parser.add_argument("--winter-cloud-boost", type=float, default=0,
                        help="Optional latitude-dependent winter cloud enhancement (0–1)")
    parser.add_argument("--pv-noise-sd", type=float, default=.02,
                        help="Relative standard deviation of one-second Gaussian PV noise")
    parser.add_argument("--heater-w", type=float, default=3000)
    parser.add_argument("--heat-loss-w-per-c", type=float, default=120)
    parser.add_argument("--pv-kw", type=float, default=4)
    parser.add_argument("--from-manifest",type=Path,help="Use an editable JSON recipe; repeat --input-dir to locate referenced files")
    from .replay import arguments
    args, expected_csv = arguments(parser,DEFAULT_BANK)
    args.cli_options=set(vars(args))-{"from_manifest"}
    args.input_options={k:(v.name if isinstance(v,Path) else v) for k,v in vars(args).items() if k in args.cli_options}
    args.expected_csv=expected_csv
    if not np.isfinite(args.background_w) or args.background_w<0 or not np.isfinite(args.outside_c):
        parser.error("Background power must be nonnegative and temperature finite")
    try:
        generate(args)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
