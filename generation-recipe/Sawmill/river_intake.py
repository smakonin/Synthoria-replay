"""One minute of direct Cedar River withdrawal for Faux Mill's pump and meter."""

from math import isfinite


def pump_minute(river_l, prior_meter_m3, head_m=None, efficiency=None):
    """Return the volume, end meter reading, mean electrical kW and kWh."""
    if not isfinite(river_l) or river_l < 0:
        raise ValueError("River withdrawal must be finite and nonnegative")
    if not isfinite(prior_meter_m3) or prior_meter_m3 < 0:
        raise ValueError("Prior meter reading must be finite and nonnegative")
    kw = 0.0
    if river_l:
        if head_m is None or not isfinite(head_m) or head_m <= 0:
            raise ValueError("Supply a positive total dynamic head for the mill pump")
        if efficiency is None or not 0 < efficiency <= 1:
            raise ValueError("Supply the mill pump wire-to-water efficiency in (0, 1]")
        # With density 1 kg/L, river_l / 60 is the mean mass flow in kg/s.
        kw = river_l * 9.80665 * head_m / (60 * 1000 * efficiency)
    return {"mill_river_l": river_l, "mill_meter_m3": prior_meter_m3 + river_l / 1000,
            "mill_pump_kw": kw, "mill_pump_kwh": kw / 60}
