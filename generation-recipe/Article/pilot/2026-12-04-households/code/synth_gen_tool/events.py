"""Account for proposals at the scheduler, before output aggregation."""
from collections import defaultdict
import csv


class EventAudit:
    fields = ["channel","event_id","start_s","proposed_end_s","delivered_end_s","status",
              "proposed_kWh","delivered_kWh","lost_nonzero_seconds","cut_interval"]

    def __init__(self,path,cadence,total):
        self.cadence=cadence
        self.total=total
        self.file=path.open("w",newline="") if path else None
        self.writer=csv.DictWriter(self.file,fieldnames=self.fields) if path else None
        if self.writer:
            self.writer.writeheader()
        self.pending={}
        self.summary=defaultdict(lambda:dict(events=0,complete=0,curtailed=0,horizon=0,
            withheld=0,proposed_kWh=0.,delivered_kWh=0.,lost_nonzero_seconds=0))
        self.intervals=defaultdict(set)

    def begin(self,name,start,wave):
        if name in self.pending:
            raise RuntimeError("Undischarged event")
        row=self.summary[name]
        visible=wave[:self.total-start]
        self.pending[name]=dict(channel=name,event_id=f"{name}-{row['events']+1}",start_s=start,
            proposed_end_s=start+len(wave),delivered_end_s=start,status="complete",
            proposed_kWh=float(visible.sum(dtype=float))/3600000,delivered_kWh=0.,
            lost_nonzero_seconds=int((visible!=0).sum()),cut_interval=None)

    def segment(self,name,start,segment,keep,finished):
        ev=self.pending[name]
        kept=segment[:keep]
        ev["delivered_kWh"]+=float(kept.sum(dtype=float))/3600000
        ev["lost_nonzero_seconds"]-=int((kept!=0).sum())
        if keep:
            ev["delivered_end_s"]=start+keep
        if keep<len(segment):
            ev["status"]="curtailed"
            ev["cut_interval"]=start//self.cadence
            self.intervals[name].add(ev["cut_interval"])
        elif ev["proposed_end_s"]>self.total and start+keep>=self.total:
            ev["status"]="horizon"
        elif not finished:
            return
        self.finish(name)

    def finish(self,name):
        ev=self.pending.pop(name)
        row=self.summary[name]
        row["events"]+=1
        row[ev["status"]]+=1
        for key in ("proposed_kWh","delivered_kWh","lost_nonzero_seconds"):
            row[key]+=ev[key]
        if self.writer:
            self.writer.writerow(ev)

    def withhold(self,name,start):
        row=self.summary[name]
        row["events"]+=1
        row["withheld"]+=1
        if self.writer:
            self.writer.writerow(dict(channel=name,event_id=f"{name}-{row['events']}",start_s=start,status="withheld"))

    def close(self):
        if self.file:
            self.file.close()
        for name,row in self.summary.items():
            row["affected_intervals"]=len(self.intervals[name])
            row["affected_fraction"]=len(self.intervals[name])/((self.total+self.cadence-1)//self.cadence)
            row["lost_kWh"]=max(0.,row["proposed_kWh"]-row["delivered_kWh"])
            row["lost_fraction"]=row["lost_kWh"]/row["proposed_kWh"] if row["proposed_kWh"] else 0.
        return dict(self.summary)
