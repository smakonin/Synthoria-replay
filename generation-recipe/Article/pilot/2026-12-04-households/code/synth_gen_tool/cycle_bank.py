"""Read packed 1 Hz whole-cycle waveforms without scheduling storage padding."""
import numpy as np


def load_cycle_bank(data, requested, appliances, scales):
    if int(data["format_version"]) != 2 or int(data["sample_period_seconds"]) != 1:
        raise ValueError("Unsupported whole-cycle waveform bank.")
    watts, offsets, labels, durations = (data[k] for k in ("watts", "offsets", "labels", "duration"))
    ids = data["sample_ids"]
    if ids.shape != labels.shape or ids.dtype.kind != "U" or len(np.unique(ids)) != len(labels):
        raise ValueError("Invalid whole-cycle sample IDs.")
    if watts.ndim != 1 or not np.isfinite(watts).all() or (watts < 0).any():
        raise ValueError("Invalid packed waveform power.")
    if (labels.ndim != 1 or labels.dtype.kind not in "iu" or not np.isin(labels,[1,2,3]).all()
            or durations.shape != labels.shape or durations.dtype.kind not in "iu" or (durations<=0).any()):
        raise ValueError("Invalid whole-cycle labels or durations.")
    if (offsets.shape != (len(labels)+1,) or offsets.dtype.kind != "i" or offsets[0] != 0
            or offsets[-1] != len(watts) or (np.diff(offsets)<=0).any()
            or not np.array_equal(np.diff(offsets),durations+np.where(labels==3,1808,608))):
        raise ValueError("Invalid whole-cycle offsets.")
    bank = {}
    for name in requested:
        indices = np.flatnonzero(labels == appliances.index(name))
        if not len(indices):
            raise ValueError(f"No {name} cycles in this waveform bank.")
        bank[name] = [watts[offsets[i]:offsets[i+1]] * scales.get(name,1.) for i in indices]
    return bank
