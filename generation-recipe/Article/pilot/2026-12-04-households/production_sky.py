"""Minute averages of native TraceGAN2/HLST clouds, anchored to the township clock."""
from functools import lru_cache
from types import SimpleNamespace
import numpy as np
import pandas as pd
from appliance_schedule import HLST
from composite_inputs import ASSUMPTIONS

START = pd.Timestamp('2015-01-01T08:00Z')


@lru_cache(maxsize=2)
def cloud_field(seed, days):
    args = SimpleNamespace(latitude=ASSUMPTIONS['latitude'], seasonal_cloud_cover=(.65,.50,.35,.55),
                           winter_cloud_boost=0., pv_noise_sd=.02)
    rng = np.random.default_rng([seed,7321])
    previous = 0.
    field = np.empty(days*1440)
    seconds = np.arange(86400)
    for day in range(days):
        transmission, previous = HLST.cloud_transmission(seconds,START+pd.Timedelta(days=day),args,rng,previous)
        field[day*1440:(day+1)*1440] = transmission.reshape(-1,60).mean(axis=1)
    return field


def sunlight_and_cloud(times,seed):
    first=int((times[0]-START).total_seconds()//60)
    end=first+len(times)
    up=HLST.sunlight(times[0],np.arange(len(times))*60,ASSUMPTIONS['latitude'],ASSUMPTIONS['longitude'])
    return up,cloud_field(seed,(end+1439)//1440)[first:end]
