"""Unbalanced radial, four-conductor load flow between the two takeoffs and customer meters.

Vector components are A/B/C/N on the primary and on three-phase secondaries.
On a centre-tapped secondary they are L1/L2/unused/N. Phase-to-neutral branch
loads and line-pair loads use the delivered terminal voltage at each iteration.
"""
import numpy as np

ROTATION = np.exp(-2j * np.pi * np.arange(3) / 3)
PHASES = 'ABC'


def split_paths(services, segments):
    """Rows are segments and columns are services. Entries identify full metered paths."""
    service_count = len(services)
    incidence = np.zeros((len(segments), service_count), dtype=bool)
    index = {edge['id']: k for k, edge in enumerate(segments)}
    primary = np.array([s['layer'].startswith('primary') for s in segments])
    paths = []
    for col, service in enumerate(services):
        ids = []
        for key in ('primary_span_ids', 'primary_cable_ids', 'secondary_span_ids', 'service_drop_id'):
            ids.extend(filter(None, service.get(key, '').split('|')))
        if len(set(ids)) != len(ids):
            raise ValueError(f"Repeated edge for {service['meter_id']}")
        edge_ids = [index[i] for i in ids]
        paths.append(ids)
        incidence[edge_ids, col] = True
    return incidence, primary, paths


class Network:
    def __init__(self, services, segments, phase_by_tx, primary_ll):
        self.services = services
        self.primary_ll = np.array([primary_ll[r['feeder_id']] for r in services])
        self.bus = np.zeros((len(services), 4), dtype=complex)
        self.bus[:, :3] = self.primary_ll[:, None] * ROTATION / np.sqrt(3)
        self.secondary_ll = np.array([float(r['secondary_voltage_ll_v']) for r in services])
        self.split = np.array([int(r['secondary_phases']) == 1 for r in services])
        self.winding = np.array([phase_by_tx.get(r['transformer_id'], 0) for r in services])
        self.idx = np.arange(len(services))
        self.turns = np.where(self.split, self.secondary_ll / 2 / (self.primary_ll / np.sqrt(3)),
                              self.secondary_ll / self.primary_ll)
        self.incidence, self.primary, self.paths = split_paths(services, segments)
        self.ev = next(i for i, r in enumerate(services) if r['customer_id'] == 'SYN-EV01')
        self.nominal_ln = np.where(self.split, self.secondary_ll/2, self.secondary_ll/np.sqrt(3))

    def secondary_source(self, primary):
        hv = primary[:, :3] - primary[:, 3:4]
        out = np.zeros_like(primary)
        out[:, :3] = self.turns[:, None] * hv
        s = self.split
        one = hv[self.idx[s], self.winding[s]] * self.turns[s]
        out[s, 0], out[s, 1], out[s, 2] = one, -one, 0
        return out

    def load_currents(self, voltage, power, ev_ports):
        ln = voltage[:, :3] - voltage[:, 3:4]
        # Three-phase balanced site demand is distributed equally on its three LN legs.
        currents = np.zeros_like(voltage)
        wye = ~self.split
        wye[self.ev] = False
        currents[wye, :3] = np.conj(power[wye, None] / (3*ln[wye]))
        # Positive household demand is an effective 60/40 split of total demand.
        # Exporting PV/batteries deliver balanced line-to-line power at 240 V.
        imp = self.split & (power.real >= 0)
        currents[imp, :2] = np.conj(power[imp, None]*np.array([.60,.40]) / ln[imp, :2])
        exp = self.split & ~imp
        between = np.conj(power[exp] / (ln[exp, 0] - ln[exp, 1]))
        currents[exp, 0], currents[exp, 1] = between, -between
        for port, (a, b) in zip(ev_ports, [(0,1), (1,2), (2,0), (0,1)]):
            delta_i = np.conj(port / (ln[self.ev, a] - ln[self.ev, b]))
            currents[self.ev, a] += delta_i
            currents[self.ev, b] -= delta_i
        currents[:, 3] = -currents[:, :3].sum(axis=1)
        return currents

    def primary_currents(self, secondary):
        high = np.zeros_like(secondary)
        high[:, :3] = secondary[:, :3] * self.turns[:, None]
        s = self.split
        high[s, :3] = 0
        high[self.idx[s], self.winding[s]] = (secondary[s, 0] - secondary[s, 1]) * self.turns[s]
        high[:, 3] = -high[:, :3].sum(axis=1)
        return high

    def flow(self, impedance, active_kw, pf, ev_ports_kw):
        # Negative active power represents unity-PF export; positive vars lag.
        q = np.maximum(active_kw, 0) * np.tan(np.arccos(pf))
        power = 1000 * (active_kw + 1j*q)
        ports = 1000 * ev_ports_kw * (1+1j*np.tan(np.arccos(pf[self.ev])))
        if abs(ports.real.sum() - power[self.ev].real) > .005:
            raise ValueError('Four port powers do not reconcile to public lot meter')
        start = self.secondary_source(self.bus)
        voltage = start.copy()
        p = self.primary
        ipath = self.incidence[p].astype(float)
        spath = self.incidence[~p].astype(float)
        # Flat start, backward current summation, forward conductor voltage drops.
        # The branch-current matrix sums every downstream service before applying Z.
        for iteration in range(40):
            loads = self.load_currents(voltage, power, ports)
            high = self.primary_currents(loads)
            currents = np.empty_like(impedance)
            currents[p] = ipath @ high
            currents[~p] = spath @ loads
            drops = currents * impedance
            primary_terminal = self.bus - ipath.T @ drops[p]
            updated = self.secondary_source(primary_terminal) - spath.T @ drops[~p]
            if np.max(abs(updated-voltage)) < 1e-8:
                break
            voltage = updated
        else:
            raise ValueError('Conductor load flow failed to converge')
        if not np.isfinite(updated).all():
            raise ValueError('Nonfinite terminal voltages')
        losses = (abs(currents)**2 * impedance.real) / 1000
        allocated = np.zeros(len(self.services))
        # Share each wire's I²R among its downstream meters in proportion to
        # their absolute current contribution on that wire. Allocation is
        # additive and nonnegative even if downstream currents cancel.
        for subset, contributions, incidence in ((p, high, ipath), (~p, loads, spath)):
            for wire in range(4):
                shares = incidence * abs(contributions[:, wire])
                denom = shares.sum(axis=1)
                per_amp = np.divide(losses[subset, wire], denom, out=np.zeros_like(denom), where=denom>0)
                allocated += shares.T @ per_amp
        if not np.isclose(allocated.sum(), losses.sum(), rtol=1e-9, atol=1e-8):
            raise ValueError('Allocated meter loss does not reconcile')
        # Verify complex source power vs loads plus each actual shared conductor.
        source_kva = (self.bus * np.conj(high)).sum(axis=1) / 1000
        for f in ('F1','F2'):
            group = np.array([r['feeder_id'] == f for r in self.services])
            used = self.incidence[:,group].any(axis=1)
            delta = source_kva[group].sum() - power[group].sum()/1000
            line_kva = (abs(currents[used])**2 * impedance[used]).sum()/1000
            if abs(delta-line_kva)>1e-5:
                raise ValueError(f'{f} source/load/loss balance error {delta-line_kva}')
        ln = abs(updated[:, :3] - updated[:, 3:4])
        ll = abs(updated[:, [0,1,2]] - updated[:, [1,2,0]])
        ln[self.split, 2] = np.nan
        ll[self.split, 1:] = np.nan
        lnmin, lnmax = np.nanmin(ln,axis=1), np.nanmax(ln,axis=1)
        llmin, llmax = np.nanmin(ll,axis=1), np.nanmax(ll,axis=1)
        drop = 100*(1 - np.minimum(lnmin/self.nominal_ln, llmin/self.secondary_ll))
        rise = 100*(np.maximum(lnmax/self.nominal_ln, llmax/self.secondary_ll)-1)
        return dict(currents=abs(currents), drop=drop, rise=rise, ll_min=llmin, ll_max=llmax,
                    ln_min=lnmin, ln_max=lnmax, loss=losses.sum(axis=1), allocated=allocated,
                    phase_voltage=updated, iterations=iteration+1)
