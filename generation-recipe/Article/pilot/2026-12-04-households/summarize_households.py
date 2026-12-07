"""Summarize the completed full-household pilot without refitting any model."""
from pathlib import Path
import os,json
ROOT=Path(__file__).resolve().parent
os.environ.setdefault('MPLCONFIGDIR',str(ROOT/'.matplotlib'))
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import font_manager

for p in (ROOT.parents[1]/'.build/preview-fonts').glob('*.ttf'):font_manager.fontManager.addfont(str(p))
plt.rcParams.update({'font.family':'Times New Roman','font.size':11,'svg.fonttype':'none',
    'axes.spines.top':False,'axes.spines.right':False})


def table(path,frame):
    frame=frame.copy();frame.insert(0,'datetime_local','');frame.insert(0,'timestamp_utc','');frame.to_csv(path,index=False)


r=pd.read_csv(ROOT/'household-run-summary.csv')
primary=r[(r.clock=='end_label')&(r.other_heat_fraction==.5)&(r.wind_policy=='wind')].copy()
assert len(r)==216 and len(primary)==144
rows=[]
for (family,mode),f in primary.groupby(['family','mode'],sort=False):
    rows.append(dict(family=family,mode=mode,runs=len(f),events=int(f.events.sum()),intact=int(f.intact.sum()),
        curtailed=int(f.curtailed.sum()),intact_pct=100*f.intact.sum()/f.events.sum(),
        proposed_appliance_kwh=float(f.proposed_appliance_kwh.sum()),delivered_appliance_kwh=float(f.delivered_appliance_kwh.sum()),
        energy_retained_pct=100*f.delivered_appliance_kwh.sum()/f.proposed_appliance_kwh.sum(),
        gross_kwh=float(f.gross_kwh.sum()),net_kwh=float(f.net_kwh.sum()),
        other_share_pct=100*f.other_kwh.sum()/f.gross_kwh.sum(),hvac_kwh=float(f.hvac_kwh.sum())))
agg=pd.DataFrame(rows);table(ROOT/'household-aggregate.csv',agg)
differences=[]
for _,row in r[~r.index.isin(primary.index)].iterrows():
    base=primary[(primary.home_id==row.home_id)&(primary.season==row.season)&(primary.family==row.family)&
        (primary.seed==row.seed)&(primary['mode']==row['mode'])].iloc[0]
    record={k:row[k] for k in ['home_id','season','mode','clock','other_heat_fraction','wind_policy']}
    for k in ['gross_kwh','net_kwh','hvac_kwh','intact','delivered_appliance_kwh','minimum_indoor_C','maximum_indoor_C']:
        record[k+'_difference']=float(row[k]-base[k])
    differences.append(record)
sens=pd.DataFrame(differences);table(ROOT/'household-sensitivity.csv',sens)
source=json.loads((ROOT/'calibration/evaluation.json').read_text())['results']
summary=dict(primary_runs=len(primary),sensitivity_runs=len(sens),all_runs=len(r),
    primary=rows,source_domain_heldout_2017=[x for x in source if x['clock']=='end_label'],
    sensitivity_max_absolute={k:float(sens[k].abs().max()) for k in sens if k.endswith('_difference')},
    all_free_events_intact=bool((r.loc[r['mode']=='guide_free','intact']==r.loc[r['mode']=='guide_free','events']).all()))
(ROOT/'household-results.json').write_text(json.dumps(summary,indent=2)+'\n')

order=['fixed_window','phase_refiner','whole_cycle'];x=np.arange(3);width=.34
fig,ax=plt.subplots(1,2,figsize=(10.4,4.7))
for axis,metric,title in zip(ax,['intact_pct','energy_retained_pct'],['Requested waveforms delivered intact','Requested appliance energy delivered']):
    for j,(mode,label,color,hatch) in enumerate([
        ('hourly_guided_appliances','Finite hourly appliance budget','#3b638c',''),('guide_free','Guide-free','#b8c9d8','//')]):
        vals=[float(agg.loc[(agg.family==f)&(agg['mode']==mode),metric].iloc[0]) for f in order]
        bars=axis.bar(x+(j-.5)*width,vals,width,label=label,color=color,edgecolor='#23384b',linewidth=.5,hatch=hatch)
        for b,v in zip(bars,vals):axis.text(b.get_x()+b.get_width()/2,v+1.4,f'{v:.1f}%',ha='center',fontsize=10)
    axis.set_xticks(x,['Fixed-window\nGAN','Phase prior/\nrefiner','Whole-cycle\nGAN']);axis.set_ylim(0,110);axis.set_yticks([0,25,50,75,100])
    axis.set_ylabel('Percent (%)');axis.set_title(title,pad=12);axis.yaxis.grid(alpha=.18);axis.set_axisbelow(True)
fig.suptitle('Actual-equipment pilot: six households and their approved routines',fontsize=15,y=.98)
handles,labels=ax[0].get_legend_handles_labels();fig.legend(handles,labels,loc='upper center',bbox_to_anchor=(.5,.91),ncol=2,frameon=False)
fig.subplots_adjust(top=.72,bottom=.26,wspace=.27)
count=int(agg.events.iloc[0]);fig.text(.5,.10,f'{count} requests per bank and mode; 24 paired household-week runs per arm.\n'
    'Physical HVAC and fixed household loads remain outside the appliance budget.\n'
    'Fixed-window/refiner blocks are not verified complete physical cycles.',ha='center',va='center',fontsize=10)
fig.savefig(ROOT/'actual-household-guidance.png',dpi=180);fig.savefig(ROOT/'actual-household-guidance.svg');plt.close(fig)

f=primary[(primary.family=='whole_cycle')&(primary['mode']=='guide_free')]
ids=['SYN-H03','SYN-H31','SYN-H05','SYN-H33','SYN-H06','SYN-H34']
fig,axes=plt.subplots(1,2,figsize=(10.5,5.1),sharey=True)
for axis,season,title in zip(axes,['winter','summer'],['Winter week','Summer week']):
    g=f[f.season==season].groupby('home_id').mean(numeric_only=True).reindex(ids)
    axis.bar(np.arange(6),g.gross_kwh,color='#b8c9d8',edgecolor='#23384b',linewidth=.6,label='Gross electricity consumption')
    axis.scatter(np.arange(6),g.net_kwh,color='#a84b13',marker='D',label='Signed net grid energy',zorder=3)
    axis.axhline(0,color='#666',lw=.6);axis.set_xticks(np.arange(6),[x[-3:] for x in ids]);axis.set_title(title)
    axis.set_xlabel('Synthetic household');axis.yaxis.grid(alpha=.18);axis.set_axisbelow(True)
axes[0].set_ylabel('Electricity (kWh per 7-day core)')
handles,labels=axes[0].get_legend_handles_labels();fig.legend(handles,labels,loc='upper center',bbox_to_anchor=(.5,.9),ncol=2,frameon=False)
fig.suptitle('Whole-cycle, guide-free scenarios with calibrated other demand and physical HVAC',fontsize=14,y=.97)
fig.subplots_adjust(top=.72,bottom=.32,wspace=.12)
fig.text(.5,.04,'Pairs share a HUE donor but retain different people, routines and equipment.\n'
    'H05 has PV and a PHEV; H34 has PV. Target scenarios use Castlegar weather.\n'
    'These are modelled scenario energies, not observed meter comparisons.',ha='center',va='bottom',fontsize=10)
fig.savefig(ROOT/'household-energy-scenarios.png',dpi=180);fig.savefig(ROOT/'household-energy-scenarios.svg');plt.close(fig)
print(json.dumps(summary,indent=2))
