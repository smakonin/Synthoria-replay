"""Production stratified tank binding, promoted without changing pilot physics.

The separate engine adds exact substep burner records and daily full-node
checkpoints. Source pilot files and all archived legacy runs remain unchanged.
"""
from __future__ import annotations
import ctypes as ct
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import subprocess
import time

import numpy as np

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
RUN=ROOT/'.private/stratified-utilities-run'
FIELDS=['outlet_start_C','outlet_end_C','sensor_start_C','mean_tank_start_C',
 'delivered40_mean_C','delivered40_min_C','miss40_duration_min','material40_duration_min','deficit40_L_K',
 'delivered30_mean_C','delivered30_min_C','miss30_duration_min','material30_duration_min','deficit30_L_K',
 'dhw_gas_GJ','tank_draw_L','standby_kJ','draw_heat_kJ','stored_change_kJ','balance_residual_kJ',
 'mean_tank_end_C','burner_fraction','mixed40_tank_L','mixed30_tank_L','outlet_mean_C','sensor_end_C',
 'burner_at_start','burner_at_end','mean_tank_min_C','mean_tank_max_C','outlet_min_C','outlet_max_C']
SUMMARY=['minutes','requested40_minutes','requested30_minutes','missed40_any_minutes','material40_any_minutes',
 'below35_any_minutes','below30_any_minutes','missed30_any_minutes','material30_any_minutes',
 'missed40_duration_min','material40_duration_min','missed30_duration_min','material30_duration_min',
 'requested40_L','requested30_L','deficit40_L_K','deficit30_L_K','minimum40_C','minimum30_C',
 'minimum_node_C','maximum_node_C','dhw_gas_GJ','tank_draw_L','standby_kJ','draw_heat_kJ',
 'net_storage_change_kJ','burner_duration_min','mean40_below39_5_minutes','mean40_below35_minutes',
 'mean30_below29_5_minutes','summed_step_residual_kJ','max_abs_step_residual_J',
 'max_Euler_diagonal_factor','burner_input_J','standby_J','draw_heat_J','whole_run_balance_residual_kJ',
 'final_burner_on']

@dataclass
class Parameters:
 nodes:int=40
 substeps:int=24
 capacity_L:float=100.
 rated_BTU_h:float=32000.
 eta:float=.78
 ua_W_K:float=3.2
 sensor_fraction:float=.3
 heated_fraction:float=.2
 jet_fraction:float=.2
 flue_fraction:float=0.
 aspect_ratio:float=2.5
 conductivity_W_m_K:float=.6

class CParameters(ct.Structure):
 _fields_=[(name,ct.c_int if name in ['nodes','substeps'] else ct.c_double) for name in Parameters.__dataclass_fields__]

DP=ct.POINTER(ct.c_double)
BP=ct.POINTER(ct.c_uint8)
def ptr(a):return a.ctypes.data_as(DP) if a is not None else None
_lib=None

def sha(path):
 with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def engine():
 global _lib
 if _lib is None:
  src=HERE/'production-stratified-thermal.c';out=HERE/'production-stratified-thermal.dylib'
  if not out.exists() or out.stat().st_mtime<src.stat().st_mtime:
   subprocess.run(['clang','-O3','-std=c11','-shared','-fPIC','-fno-fast-math','-ffp-contract=off',str(src),'-o',str(out)],check=True)
  _lib=ct.CDLL(str(out))
  _lib.tank_run.argtypes=[ct.c_size_t,DP,DP,DP,DP,DP,ct.POINTER(CParameters),DP,ct.c_int,DP,DP,DP,DP,BP,ct.c_int,DP,BP]
  _lib.tank_run.restype=ct.c_int
  _lib.tank_step.argtypes=[ct.POINTER(CParameters),DP,ct.POINTER(ct.c_int),ct.c_double,ct.c_double,ct.c_double,ct.c_double,ct.c_double,ct.c_double,DP]
  _lib.tank_step.restype=ct.c_int
  _lib.tank_geometry.argtypes=[ct.POINTER(CParameters),DP];_lib.tank_geometry.restype=ct.c_int
  _lib.tank_inversion_mix.argtypes=[ct.c_int,DP]
 return _lib

def simulate(inputs,params=Parameters(),*,initial_nodes=None,initial_burner=False,keep_output=True,node_history=False,capture_burner=False,checkpoint_stride=0):
 arrays=[np.ascontiguousarray(inputs[k],dtype=np.float64) for k in ['warm40_L','washer30_L','direct_tank_L','indoor_C','inlet_C']]
 n=len(arrays[0]);assert all(a.shape==(n,) and np.isfinite(a).all() for a in arrays)
 assert all((a>=0).all() for a in arrays[:3])
 p=CParameters(**asdict(params));init=np.ascontiguousarray(initial_nodes,dtype=np.float64) if initial_nodes is not None else None
 if init is not None:assert init.shape==(params.nodes,)
 output=np.empty((len(FIELDS),n)) if keep_output else None
 history=np.empty((n+1,params.nodes)) if node_history else None
 fire=np.empty(n*params.substeps,dtype=np.uint8) if capture_burner else None
 checkpoints_idx=np.unique(np.r_[np.arange(0,n+1,checkpoint_stride),n]).astype(np.int64) if checkpoint_stride else None
 checkpoints=np.empty((len(checkpoints_idx),params.nodes)) if checkpoint_stride else None
 checkpoint_burner=np.empty(len(checkpoints_idx),dtype=np.uint8) if checkpoint_stride else None
 final=np.empty(params.nodes);summ=np.empty(len(SUMMARY));started=time.monotonic()
 code=engine().tank_run(n,*[ptr(a) for a in arrays],ct.byref(p),ptr(init),int(initial_burner),ptr(output),ptr(final),ptr(summ),ptr(history),fire.ctypes.data_as(BP) if fire is not None else None,
 checkpoint_stride,ptr(checkpoints),checkpoint_burner.ctypes.data_as(BP) if checkpoint_burner is not None else None)
 if code:raise RuntimeError(f'tank_run failed code{code}; no clipping or discarded requests')
 summary=dict(zip(SUMMARY,summ.tolist()))
 summary.update(deficit40_kWh=summary['deficit40_L_K']*4.186/3600,
  deficit30_kWh=summary['deficit30_L_K']*4.186/3600,elapsed_seconds=time.monotonic()-started)
 return {'parameters':asdict(params),'summary':summary,'minute':dict(zip(FIELDS,output)) if output is not None else None,
         'final_nodes_C':final,'node_history':history,'burner_substep_on':fire,
         'checkpoint_minute_indices':checkpoints_idx,'checkpoint_nodes_C':checkpoints,'checkpoint_burner_on':checkpoint_burner}

