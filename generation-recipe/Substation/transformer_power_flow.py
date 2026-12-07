"""Coupled four-wire load flow for both feeders behind one nonideal station transformer."""
import numpy as np

from feeder_power_flow import Network


def allocated_wire_losses(contributions, wire_losses):
    """Allocate each physical wire's loss to absolute current contributions."""
    weights = np.abs(contributions)
    totals = weights.sum(axis=0)
    per_amp = np.divide(wire_losses, totals, out=np.zeros_like(wire_losses), where=totals > 0)
    return weights @ per_amp


def voltage_extremes(voltage, split):
    ln = np.abs(voltage[:3] - voltage[3])
    if split:
        ll = np.abs(voltage[0] - voltage[1])
        return min(ln[:2]), max(ln[:2]), ll, ll
    ll = np.abs(voltage[:3] - voltage[[1, 2, 0]])
    return min(ln), max(ln), min(ll), max(ll)


def transformer_values(record, vll):
    """One-phase full-winding or three-phase positive-sequence secondary-base impedance."""
    va = 1000 * float(record['rated_kva'])
    r = float(record['rated_load_loss_w']) / va
    z = float(record['impedance_pct']) / 100
    if not 0 <= r <= z or va <= 0:
        raise ValueError(f"Invalid short-circuit parameters for {record['transformer_id']}")
    series = complex(r, np.sqrt(z*z-r*r)) * vll**2 / va
    core_w = float(record['no_load_loss_w'])
    excitation = record.get('excitation_current_pct', '')
    magnetizing_var = 0.
    if excitation:
        no_load_va = float(excitation) * va / 100
        if no_load_va < core_w:
            raise ValueError(f"Excitation VA below core watts for {record['transformer_id']}")
        magnetizing_var = np.sqrt(no_load_va**2 - core_w**2)
    return series, complex(core_w, magnetizing_var)


class TransformerNetwork(Network):
    def __init__(self, services, segments, phases, volts, parameters, station_id):
        super().__init__(services, segments, phases, volts)
        if len(set(volts.values())) != 1:
            raise ValueError('Both feeder takeoffs must share a common station bus voltage')
        self.feeder_vll = next(iter(volts.values()))
        self.tx_ids = sorted({r['transformer_id'] for r in services})
        self.station_id = station_id
        if set(parameters) != set(self.tx_ids) | {station_id}:
            raise ValueError('Electrical parameter register does not match mapped transformers')
        self.params = parameters
        self.members = [np.array([i for i,r in enumerate(services) if r['transformer_id'] == tx])
                        for tx in self.tx_ids]
        self.first = np.array([group[0] for group in self.members])
        self.split_tx = self.split[self.first]
        self.tx_z = np.array([transformer_values(parameters[tx], self.secondary_ll[m[0]])[0]
                              for tx,m in zip(self.tx_ids,self.members)])
        self.tx_core = np.array([transformer_values(parameters[tx], self.secondary_ll[m[0]])[1]
                                 for tx,m in zip(self.tx_ids,self.members)])
        self.station_z, self.station_core = transformer_values(parameters[station_id], self.feeder_vll)
        self.ppath = self.incidence[self.primary].astype(float)
        self.spath = self.incidence[~self.primary].astype(float)
        for m in self.members:
            if not np.all(self.ppath[:,m] == self.ppath[:,m[:1]]):
                raise ValueError('Meters on a shared transformer have inconsistent primary paths')

    def excitation(self, primary_v):
        """Primary shunt on the energized side of each service bank, once per bank."""
        per_meter = np.zeros_like(primary_v)
        powers = np.zeros(len(self.tx_ids),complex)
        for j, m in enumerate(self.members):
            i = m[0]
            v = primary_v[i,:3] - primary_v[i,3]
            wires = [self.winding[i]] if self.split[i] else [0,1,2]
            y = np.conj(self.tx_core[j]) / (len(wires) * (self.feeder_vll**2 / 3))
            amps = np.zeros(4,complex)
            amps[wires] = v[wires] * y
            amps[3] = -amps[:3].sum()
            powers[j] = np.sum(v * np.conj(amps[:3])) / 1000
            per_meter[m] = amps / len(m)
        return per_meter, powers

    def service_drops(self, currents):
        """Balanced short-circuit and one-hot 120 V short-circuit equivalents."""
        drops = np.zeros_like(currents)
        powers = np.zeros(len(self.tx_ids),complex)
        shares = np.zeros(len(currents))
        loading = np.zeros(len(self.tx_ids))
        for j, m in enumerate(self.members):
            i = m[0]
            vll = self.secondary_ll[i]
            z = self.tx_z[j]
            bank = currents[m,:3].sum(axis=0)
            va = 1000 * float(self.params[self.tx_ids[j]]['rated_kva'])
            if self.split[i]:
                # Common HV part referred to a half-secondary and two independent LV halves.
                # With balanced rated end-to-end current this gives exactly the full-winding Z.
                # One-hot 120 V impedance is 0.75R + j0.60X on the 120 V,
                # half-nameplate base (Bussmann/IEEE transformer data, p. 6).
                z_hv = complex(z.real/8, z.imag/5)
                z_leg = complex(z.real/4, z.imag/10)
                wires = np.column_stack((currents[m,0], currents[m,1], currents[m,0]-currents[m,1]))
                loss = np.abs(wires.sum(axis=0))**2 * np.array([z_leg,z_leg,z_hv]) / 1000
                common = z_hv * (bank[0]-bank[1])
                drops[m,0] = z_leg*bank[0] + common
                drops[m,1] = z_leg*bank[1] - common
                loading[j] = 100 * max(abs(bank[0]),abs(bank[1])) / (va/vll)
            else:
                wires = currents[m,:3]
                loss = np.abs(bank)**2 * z / 1000
                drops[m,:3] = z * bank
                loading[j] = 100 * max(abs(bank)) / (va/(np.sqrt(3)*vll))
            powers[j] = loss.sum()
            shares[m] = allocated_wire_losses(wires, loss.real)
        return drops, powers, shares, loading

    def solve(self, line_z, active_kw, pf, ports_kw, boost_pct):
        q = np.maximum(active_kw,0) * np.tan(np.arccos(pf))
        power = 1000 * (active_kw+1j*q)
        ports = 1000*ports_kw*(1+1j*np.tan(np.arccos(pf[self.ev])))
        if abs(ports.real.sum() - power[self.ev].real) > .005:
            raise ValueError('Public EV meter and port powers disagree')
        source = self.bus[0].copy() * (1 + boost_pct/100)
        primary_v = np.broadcast_to(source,self.bus.shape).copy()
        meter_v = self.secondary_source(primary_v)
        p, ip, sp = self.primary, self.ppath, self.spath
        for iteration in range(80):
            load_i = self.load_currents(meter_v,power,ports)
            shunt_i, service_core = self.excitation(primary_v)
            high_i = self.primary_currents(load_i) + shunt_i
            station_i = high_i.sum(axis=0)
            bus = source.copy()
            bus[:3] -= self.station_z * station_i[:3]
            line_i = np.empty_like(line_z)
            line_i[p] = ip @ high_i
            line_i[~p] = sp @ load_i
            line_drops = line_z * line_i
            pri = bus - ip.T @ line_drops[p]
            service_drops, service_series, service_alloc, service_loading = self.service_drops(load_i)
            secondary = self.secondary_source(pri) - service_drops
            new_meter = secondary - sp.T @ line_drops[~p]
            residual = max(np.max(abs(pri-primary_v)),np.max(abs(new_meter-meter_v)))
            primary_v, meter_v = pri, new_meter
            if residual < 1e-8:
                break
        else:
            raise ValueError('Transformer load flow failed to converge')
        if not np.isfinite(meter_v).all():
            raise ValueError('Nonfinite transformer load flow')

        line_s = np.abs(line_i)**2 * line_z / 1000
        station_per_wire = self.station_z * np.abs(station_i[:3])**2 / 1000
        station_series = station_per_wire.sum()
        # The constant energized 60 kV source supplies T1's high-side shunt.
        station_core = self.station_core / 1000
        source_kva = np.sum(source * np.conj(station_i)) / 1000 + station_core
        total_loss = line_s.sum() + service_core.sum() + service_series.sum() + station_series + station_core
        if abs(source_kva - power.sum()/1000 - total_loss) > 1e-6:
            raise ValueError('Source power does not reconcile to meter powers plus physical losses')
        line_alloc = np.zeros(len(self.services))
        for subset, contributions, path in ((p,high_i,ip), (~p,load_i,sp)):
            for wire in range(4):
                share = path * np.abs(contributions[:,wire])
                den = share.sum(axis=1)
                per_amp = np.divide(line_s[subset,wire].real, den, out=np.zeros_like(den), where=den>0)
                line_alloc += share.T @ per_amp
        core_alloc = np.zeros(len(self.services))
        for j,m in enumerate(self.members):
            core_alloc[m] = service_core[j].real / len(m)
        station_series_alloc = allocated_wire_losses(high_i[:,:3],station_per_wire.real)
        station_core_alloc = np.full(len(self.services),station_core.real/len(self.services))
        allocations = np.column_stack((line_alloc,core_alloc,service_alloc,station_core_alloc,station_series_alloc))
        loss_categories = [line_s.sum().real, service_core.sum().real, service_series.sum().real,
                           station_core.real, station_series.real]
        if not np.allclose(allocations.sum(axis=0), loss_categories, rtol=1e-9, atol=1e-8):
            raise ValueError('Physical losses differ from allocations')
        values = np.array([voltage_extremes(v,s) for v,s in zip(meter_v,self.split)])
        ratios = values / np.column_stack((self.nominal_ln,self.nominal_ln,self.secondary_ll,self.secondary_ll))
        drop, rise = 100*(1-np.min(ratios[:,[0,2]],axis=1)), 100*(np.max(ratios[:,[1,3]],axis=1)-1)
        station_loading = 100 * max(abs(station_i[:3])) / (
            1000*float(self.params[self.station_id]['rated_kva'])/(np.sqrt(3)*self.feeder_vll))
        return dict(values=values, drop=drop, rise=rise, service_series=service_series,
                    service_core=service_core, service_loading=service_loading, station_loading=station_loading,
                    secondary=secondary[self.first], primary=primary_v[self.first], bus=bus, source=source,
                    station_bus_pu=np.mean(np.abs(bus[:3]))/(self.feeder_vll/np.sqrt(3)),
                    primary_current=station_i, currents=np.abs(line_i), line_loss=line_s.real.sum(axis=1), allocations=allocations,
                    station_series=station_series, station_core=station_core, source_kva=source_kva,
                    iterations=iteration+1)
