"""Compare every logical timestamp and value while deduplicating hard-linked meter tables."""
import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

import h5py
import numpy as np
import pandas as pd


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def compare_table(rebuilt, issued):
    if rebuilt.shape != issued.shape or rebuilt.dtype != issued.dtype:
        raise ValueError(f'Schema mismatch at {rebuilt.name}')
    changed = 0
    maximum = 0.0
    for start in range(0, len(rebuilt), 131072):
        a, b = rebuilt[start:start+131072], issued[start:start+131072]
        if not np.array_equal(a['index'], b['index']):
            raise ValueError(f'Timestamp mismatch at {rebuilt.name}')
        for field in a.dtype.names:
            if field == 'index':
                continue
            x, y = a[field], b[field]
            if not np.isfinite(x).all() or not np.isfinite(y).all():
                raise ValueError(f'Nonfinite value at {rebuilt.name}')
            changed += int(np.count_nonzero(x != y))
            maximum = max(maximum, float(np.max(np.abs(x-y))))
    return len(rebuilt), changed, maximum


def compare(work, reference):
    actual = work/'combined.h5'
    expected = reference/'synthoria.h5'
    groups = defaultdict(lambda: dict(series=0, values=0, unequal_values=0, unequal_series=0, max_absolute_difference=0.0))
    cache = {}
    units = {}
    metadata_differences = []
    with pd.HDFStore(actual, 'r') as left, pd.HDFStore(expected, 'r') as right:
        for i in range(1,182):
            key = f'/building{i}'
            original = right.get_node(key)._v_attrs.metadata
            if left.get_node(key)._v_attrs.metadata != original:
                metadata_differences.append(i)
            if i >= 120:
                units[i] = {f'meter{k}':v['unit'] for k,v in original['elec_meters'].items()}
        first, second = left.root._v_attrs.metadata, right.root._v_attrs.metadata
        root_changes = sorted(k for k in first.keys()|second.keys() if first.get(k)!=second.get(k))
    with h5py.File(actual) as a, h5py.File(expected) as b:
        if set(a) != set(b) or len(a) != 181:
            raise ValueError('Building sets differ')
        registers = sorted(k for k in b.attrs if k.startswith('network_'))
        if len(registers)!=6: raise ValueError(registers)
        matching_registers = [k for k in registers if k in a.attrs and bytes(a.attrs[k])==bytes(b.attrs[k])
                              and a.attrs.get_id(k).dtype==b.attrs.get_id(k).dtype]
        for building in a:
            i = int(building.removeprefix('building'))
            elec = building+'/elec'
            if set(a[elec]) != set(b[elec]):
                raise ValueError(elec)
            for meter in a[elec]:
                path = f'{elec}/{meter}/table'
                x, y = a[path], b[path]
                pair = h5py.h5o.get_info(x.id).addr,h5py.h5o.get_info(y.id).addr
                if pair not in cache:
                    cache[pair] = compare_table(x,y)
                rows, changed, maximum = cache[pair]
                category = ('facilities' if i < 8 else 'household_power_W' if i < 64 else
                            'household_energy_kWh' if i < 120 else 'grid_'+units[i][meter])
                g = groups[category]
                g['series'] += 1
                g['values'] += rows
                g['unequal_values'] += changed
                g['unequal_series'] += changed > 0
                g['max_absolute_difference'] = max(g['max_absolute_difference'],maximum)
    if sum(g['values'] for g in groups.values()) != 2989817856:
        raise ValueError('Incomplete comparison')
    return dict(groups=groups,building_metadata_differences=metadata_differences,root_metadata_differences=root_changes,matching_registers=matching_registers,unique_table_pairs=len(cache),timestamps='all equal',issued_sha256=digest(expected),rebuilt_sha256=digest(actual))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('work','reference','output'):
        p.add_argument(name,type=Path)
    args = p.parse_args()
    args.output.write_text(json.dumps(compare(args.work,args.reference),indent=2)+'\n')
