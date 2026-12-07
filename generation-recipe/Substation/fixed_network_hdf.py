"""Publish and read back the dedicated NILMTK West Hydro fixed-clock archive."""
from pathlib import Path
import warnings

import numpy as np
import pandas as pd
from nilmtk import DataSet

STATION_FIELDS = (
    'station_source_kw', 'station_source_kvar', 'station_core_loss_kw', 'station_winding_loss_kw',
    'bus_ln_a_v', 'bus_ln_b_v', 'bus_ln_c_v', 'bus_ll_min_v', 'bus_ll_max_v', 'bus_120v_base',
    'station_loading_pct', 'tap_position', 'tap_change', 'tap_next_change',
)
FEEDER_FIELDS = ('head_kw', 'head_kvar', 'customer_kw', 'conductor_loss_kw',
                 'service_core_loss_kw', 'service_winding_loss_kw')
METER_FIELDS = ('ln_min_v', 'ln_max_v', 'll_min_v', 'll_max_v')


def measurement(name):
    if name.endswith('_kw'):
        return 'power', 'active', 'W', 1000
    if name.endswith('_kvar'):
        return 'power', 'reactive', 'var', 1000
    if name.endswith('_v') or name == 'bus_120v_base':
        return 'voltage', '', 'V', 1
    return 'state', '', '%' if name.endswith('_pct') else 'tap steps', 1


def channels(series, volts, columns, services):
    """One category per building and one named measurement per ElecMeter."""
    buildings = []
    for i, (site, names) in enumerate([
            ('SUB01', STATION_FIELDS),
            ('F1', ['f1_' + key for key in FEEDER_FIELDS]),
            ('F2', ['f2_' + key for key in FEEDER_FIELDS])], start=1):
        buildings.append((i, site, None, [(name, series[:, columns.index(name)]) for name in names]))

    facility = {'SYN-M-MILL01': 60, 'SYN-M-GAS01': 61, 'SYN-M-EV01': 62}
    for j, service in enumerate(services):
        meter = service['meter_id']
        b = facility[meter] if meter in facility else 3 + int(meter.removeprefix('SYN-M'))
        buildings.append((b, meter, service, [(name, volts[:, j, k]) for k, name in enumerate(METER_FIELDS)]))
    if sorted(b[0] for b in buildings) != list(range(1,63)):
        raise ValueError('Expected station, two feeder heads, 56 residential meters and three facility meters')
    return sorted(buildings, key=lambda x: x[0])


def write_network_hdf(stage, series, volts, columns, services, control=None):
    """Save one table per electrical channel and validate every published sample via NILMTK."""
    path = Path(stage) / 'west-hydro.h5'
    n = len(series)
    if n == 0 or series.shape != (n, 26) or volts.shape != (n, 59, 4) or len(services) != 59:
        raise ValueError('Unexpected network input shape')
    index = pd.date_range('2015-01-01T08:00Z', periods=n, freq='min', name='timestamp_utc')
    buildings = channels(series, volts, list(columns), services)
    devices = {}
    mapping = {}
    with pd.HDFStore(path, mode='w', complevel=1, complib='zlib') as store:
        for b, site, service, fields in buildings:
            descriptors = {}
            mapping[str(b)] = dict(site=site, channels={})
            for j, (name, raw) in enumerate(fields, 1):
                kind, ac, unit, factor = measurement(name)
                model = f'WestHydro_60s_{kind}' + ('_' + ac if ac else '')
                item = dict(physical_quantity=kind)
                if ac:
                    item['type'] = ac
                devices[model] = dict(model=model, sample_period=60, max_sample_period=60, measurements=[item])
                key = f'/building{b}/elec/meter{j}'
                # Both line-to-line extrema are the same physical voltage on a
                # two-wire 240 V pair. Retain two named measurements via a hard link.
                if service is not None and j == 4 and service['secondary_voltage_ll_v'] == '240':
                    if not np.array_equal(fields[2][1], raw):
                        raise ValueError(f'Different line-to-line extrema for centre-tapped meter {site}')
                    store._handle.create_hard_link(f'/building{b}/elec', 'meter4', f'/building{b}/elec/meter3')
                else:
                    arr = np.asarray(raw) * factor
                    if not np.isfinite(arr).all():
                        raise ValueError(f'Nonfinite values for {site} {name}')
                    frame = pd.DataFrame(arr, index=index, columns=pd.MultiIndex.from_tuples(
                        [(kind, ac)], names=['physical_quantity','type']))
                    store.put(key, frame, format='table', index=False)
                descriptor = dict(device_model=model, data_location=key, name=name, unit=unit)
                if j == 1:
                    descriptor['site_meter'] = True
                else:
                    descriptor['submeter_of'] = 1
                descriptors[j] = descriptor
                mapping[str(b)]['channels'][str(j)] = dict(name=name, unit=unit, quantity=kind, ac_type=ac)
            meta = dict(instance=b, original_name=site, elec_meters=descriptors, appliances=[])
            if service is not None:
                meta.update({k: service[k] for k in ('customer_id','feeder_id','meter_id','transformer_id')})
                meta['transformer_nameplate_kva'] = float(service['transformer_nameplate_kva'])
                mapping[str(b)].update(transformer_id=meta['transformer_id'],
                                       transformer_nameplate_kva=meta['transformer_nameplate_kva'])
            store.get_node(f'/building{b}')._v_attrs.metadata = meta
        root_meta = dict(name='WestHydroFixed2015_2017', timezone='Etc/GMT+8',
            datetime_local_offset='-08:00', interval_start_timezone='UTC', interval_seconds=60,
            description='Fixed-clock West Hydro simulation. Named ElecMeters represent network boundaries, internal losses, tap diagnostics or voltage extrema. These quantities do not add as appliance loads.',
            meter_devices=devices)
        if control is not None:
            root_meta['station_voltage_control'] = control
        store.root._v_attrs.metadata = root_meta
    count = 0
    with warnings.catch_warnings():
        # NILMTK emits an empty-appliance warning for synthetic network nodes.
        warnings.filterwarnings('ignore', message="Building .* has an empty 'appliances' list.")
        dataset = DataSet(str(path))
        try:
            if control is not None and dataset.metadata.get('station_voltage_control') != control:
                raise ValueError('NILMTK station controller settings differ after readback')
            if set(dataset.buildings) != {b for b, _, _, _ in buildings}:
                raise ValueError('NILMTK building IDs differ after readback')
            for b, site, service, fields in buildings:
                if service is not None:
                    building = dataset.buildings[b].metadata
                    if (building['transformer_id'] != service['transformer_id'] or
                            building['transformer_nameplate_kva'] != float(service['transformer_nameplate_kva'])):
                        raise ValueError(f'Incorrect transformer assignment or rating for {site}')
                for j, (name, raw) in enumerate(fields, 1):
                    meter = dataset.buildings[b].elec[j]
                    kind, ac, unit, factor = measurement(name)
                    if meter.metadata['name'] != name or meter.metadata['unit'] != unit:
                        raise ValueError(f'NILMTK measurement metadata differ for {site}, {name}')
                    pos = 0
                    for chunk in meter.load(columns=[(kind, ac)], chunksize=n+1):
                        end = pos + len(chunk)
                        if not chunk.index.equals(index[pos:end]) or chunk.shape[1] != 1:
                            raise ValueError(f'NILMTK UTC clock or columns differ for {site}, {name}')
                        if not np.array_equal(chunk.iloc[:,0].to_numpy(), raw[pos:end]*factor):
                            raise ValueError(f'NILMTK values differ for {site}, {name}, row {pos}')
                        pos = end
                    if pos != n:
                        raise ValueError(f'NILMTK incomplete series at {site}, {name}')
                    count += 1
        finally:
            dataset.store.close()
    return dict(file=path.name, buildings=len(buildings), series=count, samples_per_series=n,
                sample_values_checked=count*n, max_value_error=0, timezone='Etc/GMT+8',
                first_utc=str(index[0]), last_utc=str(index[-1]), units='W, var, V, percent, tap steps',
                scope='Standalone NILMTK tables at the station, both feeder heads and all 59 billing meters',
                building_map=mapping)
