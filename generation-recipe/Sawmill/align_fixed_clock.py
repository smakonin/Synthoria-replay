"""Align the issued Faux Mill scenario to the township fixed UTC-08:00 calendar."""
import argparse
import json
from datetime import timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from generate_faux_mill import (ANNUAL_KWH, ANNUAL_RIVER_L, COMPONENTS, EFFICIENCY,
                                HEAD_M, HERE, ROOT, sha)

FIXED = timezone(timedelta(hours=-8))
SOURCE = HERE / 'Generated'
MINUTE = 'faux-mill-minute.csv'
QUARTER = 'faux-mill-quarter-hour.csv'
ENERGY = 'faux-mill-quarter-hour-energy.csv'
REPORT = 'faux-mill-fixed-validation.json'
SCHEDULED = ('saw_line_kw', 'planer_kw', 'extraction_conveyors_kw',
             'evening_secondary_kw', 'maintenance_kw')


def require(test, message):
    if not test:
        raise ValueError(message)


def prefix(times):
    return {'timestamp_utc': times.tz_convert('UTC').strftime('%Y-%m-%dT%H:%M:%SZ'),
            'datetime_local': times.tz_convert(FIXED).strftime('%Y-%m-%d %H:%M:%S-08:00')}


def write_csv(path, times, data):
    # Serialize from contiguous blocks to limit large string-column allocations.
    for start in range(0, len(times), 50000):
        block = slice(start, start + 50000)
        content = dict(prefix(times[block]), **{k: v[block] for k, v in data.items()})
        pd.DataFrame(content).to_csv(path, index=False, mode='a' if start else 'w',
                                    header=start == 0, float_format='%.9f')


def water_batches(power, years, factor, manifest):
    """Recover shift duty on the quarter-hour using the issued mill's calibration."""
    q = {k: power[k].reshape(-1, 15).mean(axis=1)
         for k in ('saw_line_kw', 'planer_kw', 'evening_secondary_kw', 'kilns_kw')}
    water = np.zeros(len(years))
    for y in (2015, 2016, 2017):
        mask = years[::15] == y
        production = factor[::15][mask] * manifest['calibration_scales'][str(y)]
        duty = (q['saw_line_kw'][mask]/100 + q['planer_kw'][mask]/75 +
                q['evening_secondary_kw'][mask]/25) / production
        kilns = q['kilns_kw'][mask]
        weight = np.repeat(.2 * kilns / kilns.mean() + .8 * duty, 15)
        desired = weight * (ANNUAL_RIVER_L / weight.sum())
        deliveries = np.diff(np.r_[0., np.floor(np.cumsum(desired)/60)]) * 60.
        deliveries[-1] += ANNUAL_RIVER_L - deliveries.sum()
        remaining = np.cumsum(desired - deliveries)
        require(remaining.min() > -1.e-6 and remaining.max() <= 60.000001, 'Intake volume residual')
        require(np.all((0 <= deliveries) & (deliveries <= 60)), 'Unexpected pump pulse')
        water[years == y] = deliveries
    return water


def generate(stage):
    baseline = SOURCE / 'faux-mill-minute-2015-2017.csv.gz'
    calendar = pd.read_csv(SOURCE / 'operating-calendar.csv')
    manifest = json.loads((SOURCE / 'manifest.json').read_text())
    require(sha(baseline) == manifest['outputs'][baseline.name], 'Historical mill series hash mismatch')
    require(sha(SOURCE/'operating-calendar.csv') == manifest['outputs']['operating-calendar.csv'],
            'Historical calendar hash mismatch')
    source = pd.read_csv(baseline)
    times = pd.date_range('2015-01-01 08:00Z', '2018-01-01 08:00Z', freq='min', inclusive='left')
    require(np.array_equal(pd.to_datetime(source.interval_start_utc, utc=True).to_numpy(),
                           times.to_numpy()), 'Historical UTC grid differs')
    civil = times.tz_convert('America/Vancouver')
    fixed = times.tz_convert(FIXED)
    years = fixed.year.to_numpy()
    # A civil summer wall minute belongs one UTC hour later on a fixed -08 clock.
    # Spring/fall transition anomalies affect Sunday at rest, never a shift.
    civil_wall = civil.tz_localize(None).to_numpy(dtype='datetime64[m]')
    fixed_wall = fixed.tz_localize(None).to_numpy(dtype='datetime64[m]')
    offsets = (civil_wall - fixed_wall).astype('timedelta64[m]').astype(int)
    require(np.isin(offsets, [0, 60]).all(), 'Unexpected source UTC offset')
    target = np.arange(len(times)) + offsets
    multiplicity = np.bincount(target, minlength=len(times))
    require(len(multiplicity) == len(times) and (multiplicity == 0).sum() == 180
            and (multiplicity == 2).sum() == 180, 'Transition-hour mapping mismatch')

    power = {}
    for name in SCHEDULED:
        values = source[name].to_numpy()
        require(not values[multiplicity[target] == 2].any(), f'{name}: active autumn overlap')
        power[name] = np.bincount(target, weights=values, minlength=len(times))
    power['kilns_kw'] = source.kilns_kw.to_numpy()
    day = np.arange(len(times)) // 1440
    require(len(calendar) == 1096 and calendar.local_date.tolist() == fixed[::1440].strftime('%Y-%m-%d').tolist(),
            'Staffing calendar differs')
    staffed = calendar.staffed_workday.to_numpy(dtype=bool)[day]
    clock = np.arange(len(times)) % 1440
    primary = staffed & (clock >= 390) & (clock < 870)
    evening = staffed & (clock >= 900) & (clock < 1350)
    primary_break = ((clock >= 570) & (clock < 585)) | ((clock >= 720) & (clock < 750))
    evening_break = ((clock >= 1110) & (clock < 1140)) | ((clock >= 1260) & (clock < 1275))
    windows = [primary & ~primary_break] * 3 + [evening & ~evening_break,
                                                staffed & (clock >= 405) & (clock < 885)]
    for name, allowed in zip(SCHEDULED, windows):
        require(np.array_equal(power[name] > 0, allowed), f'{name}: staff/break schedule mismatch')
    source_staff = (source.primary_shift.to_numpy(dtype=bool) | source.evening_shift.to_numpy(dtype=bool))
    source_clock = (clock + offsets) % 1440
    source_night = (source_clock < 480) | (source_clock >= 1020)
    night = (clock < 480) | (clock >= 1020)
    # Keep the original elapsed-clock standby and seasonal component, including
    # the per-quarter variation. Adjust the staffed and night-lighting terms.
    old = source.site_services_kw.to_numpy().reshape(-1,15)
    q0 = old.mean(axis=1)
    added = (2.5*((primary | evening).astype(int) - source_staff.astype(int)) +
             .8*(night.astype(int) - source_night.astype(int)))
    require(np.all(added.reshape(-1,15) == added[::15,None]), 'Schedule split a service quarter')
    power['site_services_kw'] = (old * ((q0 + added[::15])/q0)[:,None]).reshape(-1)
    water = water_batches(power, years, calendar.daily_production_factor.to_numpy()[day], manifest)
    pump_factor = 9.80665*HEAD_M/(60000*EFFICIENCY)
    power['river_pump_kw'] = water * pump_factor
    channels = {k: power[k] for k in COMPONENTS}
    total = np.sum(list(channels.values()), axis=0)
    require(np.isfinite(total).all() and min(v.min() for v in channels.values()) >= 0, 'Invalid mill power')
    channels['total_kw'] = total
    data = dict(channels, mill_river_l=water, mill_meter_m3=np.cumsum(water)/1000,
                primary_shift=primary.astype('int8'), evening_shift=evening.astype('int8'),
                staffed_workday=staffed.astype('int8'))
    write_csv(stage/MINUTE, times, data)
    q = {k: v.reshape(-1,15).mean(axis=1) for k,v in channels.items()}
    write_csv(stage/QUARTER, times[::15], q)
    write_csv(stage/ENERGY, times[::15], {k.replace('_kw','_kwh'): v/4 for k,v in q.items()})

    annual = {}
    for y in (2015,2016,2017):
        ix = years == y
        index = int(np.flatnonzero(ix)[0] + np.argmax(total[ix]))
        energy = total[ix].sum()/60
        require(abs(energy-ANNUAL_KWH) < 1.e-5 and abs(water[ix].sum()-ANNUAL_RIVER_L) < 1.e-6,
                'Annual site energy or intake target mismatch')
        delta = {k: float((power[k][ix] - source[k].to_numpy()[ix]).sum()/60) for k in COMPONENTS}
        require(max(map(abs,delta.values())) < 1.e-5, 'Annual component energy changed')
        annual[str(y)] = dict(minutes=int(ix.sum()), energy_kwh=float(energy),
                              river_m3=float(water[ix].sum()/1000), pump_kwh=float(power['river_pump_kw'][ix].sum()/60),
                              peak_kw=float(total[index]), peak_utc=times[index].isoformat(),
                              component_energy_change_kwh=delta)
    # Check all serialized rows independently from the processor's in-memory sums.
    # Compare every published power and cumulative water column at its written precision.
    position = 0
    for frame in pd.read_csv(stage/MINUTE, chunksize=100000):
        segment = slice(position, position + len(frame))
        expected = prefix(times[segment])
        for k in expected:
            require(np.array_equal(frame[k].to_numpy(),expected[k]), f'{k}: minute readback')
        for k in data:
            require(np.allclose(frame[k].to_numpy(),data[k][segment],rtol=0,atol=5.1e-10),
                    f'{k}: minute readback')
        position += len(frame)
    require(position == len(times), 'Incomplete fixed mill file')
    for name, divisor in ((QUARTER,1), (ENERGY,4)):
        f = pd.read_csv(stage/name)
        clocks = prefix(times[::15])
        for k in clocks:
            require(np.array_equal(f[k].to_numpy(),clocks[k]), f'{name}: timestamp readback')
        for k,v in q.items():
            col = k if divisor == 1 else k.replace('_kw','_kwh')
            require(np.allclose(f[col],v/divisor,rtol=0,atol=5.1e-10), f'{name}: quarter readback')

    report = dict(model='FauxMill-EPQ-v1 fixed-clock alignment', timezone='UTC-08:00',
                  rows=len(times), quarter_rows=len(times)//15, fixed_local_days=len(calendar),
                  staffed_days=int(calendar.staffed_workday.sum()),
                  daylight_shifted_staffed_days=int(np.sum(staffed[720::1440] & (offsets[720::1440]==60))),
                  absent_and_doubled_civil_labels_each=int((multiplicity==0).sum()),
                  original_kiln_identical_each_utc_minute=bool(np.array_equal(power['kilns_kw'],source.kilns_kw)),
                  max_batch_l=float(water.max()), changed_pumping_minutes=int(np.sum(water != source.mill_river_l)),
                  meter_final_m3=float(data['mill_meter_m3'][-1]), annual=annual,
                  validated='Continuous UTC and fixed local clock, every scheduled sample/window/break, kiln identity, annual per-channel conservation, intake batching, all output clocks and numeric fields after CSV readback.',
                  source_sha256={str(p.relative_to(ROOT)):sha(p) for p in (baseline,SOURCE/'manifest.json',
                                  SOURCE/'operating-calendar.csv',Path(__file__).resolve())},
                  file_sha256={name:sha(stage/name) for name in (MINUTE,QUARTER,ENERGY)})
    (stage/REPORT).write_text(json.dumps(report, indent=2, allow_nan=False)+'\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=ROOT/'final_dataset/facilities-fixed')
    out = parser.parse_args().output_dir
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.mill-align-', dir=out) as tmp:
        stage = Path(tmp)
        generate(stage)
        for name in (MINUTE, QUARTER, ENERGY, REPORT):
            (stage/name).replace(out/name)
    print(f'Validated and published fixed-clock Faux Mill series at {out}')


if __name__ == '__main__':
    main()
