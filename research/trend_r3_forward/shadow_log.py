# AFS shadow tracker log helpers (AFS-0861). LOG ONLY: no orders, no VPS. Used by shadow_daily.py.
#  - RevisionLog: append-only JSONL with revision markers (the first version of a key is never rewritten or dropped).
#  - log_trend(): trend_daily_v1_R3 records for every completed bar since the shadow start (late bars backfilled, corrections as revisions).
#  - FOMC_DAYS / next_fomc(): FOMC decision days from federalreserve.gov, and a lookup that fails safe when the list runs out.
import json,os
import pandas as pd

# ---------- FOMC decision days (second day of each scheduled meeting) ----------
# Source: https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm (page "Last Update: December 09, 2026", read 2026-12-13).
# Meeting dates published there: 2026 Jan 27-28, Mar 17-18, Apr 28-29, Jun 16-17, Jul 28-29, Sep 15-16, Oct 27-28, Dec 8-9;
# 2027 Jan 26-27, Mar 16-17, Apr 27-28, Jun 8-9, Jul 27-28, Sep 14-15, Oct 26-27, Nov 16-17; 2028 Jan 25-26 (listed as a two-day meeting).
# The Fed marks every date tentative until confirmed at the prior meeting. Do not add dates the Fed has not published.
FOMC_DAYS=['2026-10-28','2026-12-09',
           '2027-01-27','2027-03-17','2027-04-28','2027-06-09','2027-07-28','2027-09-15','2027-10-27','2027-11-17',
           '2028-01-26']
def next_fomc(days,today):
    """Next decision day on or after today (ISO strings), or None when the list has run out."""
    return next((d for d in sorted(days) if d>=today),None)

def fomc_status(days,today):
    """(next decision day or None, problem text or None). An exhausted list is a warning, never an exception."""
    nxt=next_fomc(days,today)
    if nxt is None: return None,f"FOMC date list exhausted (last {max(days)}); E4 cannot detect FOMC days. Extend FOMC_DAYS in shadow_log.py from federalreserve.gov"
    return nxt,None

# ---------- append-only log with revisions ----------
META={'ts_et','key','revision','supersedes_ts','backfill'}
# ---------- held price revisions (QA AFS-0865) ----------
# A revision that changes a logged price field is NOT applied unless the record's label is on the reviewed allow-list. It is written as a
# 'revision_held' record under its own key (held|<key>) so readers that take the last line per key keep the logged value, and it is listed
# as a problem. Non-price changes, first writes and backfills of never-logged keys are unaffected.
ACCEPT_REVISION_LABELS={'2026-11-25'}  # all roots; QA AFS-0865 cluster A: recomputed value is the completed Thanksgiving trade-date bar
PRICE_FIELDS={'close_raw','fill_raw','entry_raw','exit_raw','open_raw','high_raw','low_raw','stop_next_session_raw','stop_next_raw',
              'mark_net_after_costs','net_after_costs','trail_anchor_raw'}
def _is_price_field(k): return k in PRICE_FIELDS or k.endswith('_raw') or k.startswith('stop') or 'net' in k or k in ('o','h','l','c')
def price_changes(prev,rec):
    """{field: (logged, recomputed)} for price-bearing fields whose value differs."""
    out={}
    for k in (set(prev)|set(rec))-META:
        if _is_price_field(k) and prev.get(k)!=rec.get(k): out[k]=(prev.get(k),rec.get(k))
    return out
def _label(rec): return rec.get('bar_label') or rec.get('session_label') or rec.get('date')
def _norm(d): return json.loads(json.dumps(d,default=str))
def _payload(rec): return {k:v for k,v in rec.items() if k not in META}
class RevisionLog:
    """Reads LOG (last line per key = current version). add() writes a new key once; for revisable keys a changed payload is appended
    as a new line with the same key, revision=n+1 and supersedes_ts. Nothing already in the file is ever edited or removed.
    Readers must take the LAST line per key (see latest_by_key); a line with type 'revision_void' means the key is withdrawn."""
    def __init__(self,path,ts):
        self.path=path; self.ts=ts; self.latest={}; self.new=[]; self.revised=0; self.voided=0; self.held=[]; self.held_keys=set(); self.seen_keys=set()
        if os.path.exists(path):
            for l in open(path):
                try: rec=json.loads(l); self.latest[rec['key']]=rec; self.seen_keys.add(rec['key'])
                except Exception: pass
    def add(self,key,revisable=False,backfill=False,**kw):
        rec=_norm(dict(ts_et=self.ts,key=key,**kw)); prev=self.latest.get(key)
        if prev is None:
            if backfill: rec['backfill']=True
        else:
            if not revisable or _payload(prev)==_payload(rec): return False
            changes=price_changes(prev,rec); lab=_label(prev) or _label(rec)
            if prev.get('type')!='revision_void' and changes and str(lab) not in ACCEPT_REVISION_LABELS:
                self._hold(key,prev,rec,changes,lab); return False
            rec['revision']=prev.get('revision',0)+1; rec['supersedes_ts']=prev['ts_et']; self.revised+=1
        self.new.append(rec); self.latest[key]=rec; self.seen_keys.add(key); return True
    def _hold(self,key,prev,rec,changes,lab):
        held_key='held|'+key
        payload={k:v for k,v in rec.items() if k not in META}
        old=self.latest.get(held_key)
        if old is not None and old.get('recomputed')==payload: return   # same held revision already recorded; do not repeat it every run
        h=dict(ts_et=self.ts,key=held_key,type='revision_held',held_key=key,rule=rec.get('rule'),instrument=rec.get('instrument'),label=lab,
               reason='price revision not on the reviewed allow-list; logged value kept',
               changed={k:{'logged':a,'recomputed':b} for k,(a,b) in changes.items()},recomputed=payload)
        if old is not None: h['revision']=old.get('revision',0)+1; h['supersedes_ts']=old['ts_et']
        self.new.append(h); self.latest[held_key]=h; self.held.append(h); self.held_keys.add(key)
    def void(self,key,reason):
        prev=self.latest.get(key)
        if prev is None or prev.get('type')=='revision_void': return False
        rec=dict(ts_et=self.ts,key=key,type='revision_void',voids_type=prev.get('type'),rule=prev.get('rule'),instrument=prev.get('instrument'),
                 label=prev.get('bar_label') or prev.get('session_label'),reason=reason,revision=prev.get('revision',0)+1,supersedes_ts=prev['ts_et'])
        self.new.append(rec); self.latest[key]=rec; self.voided+=1; return True
    def flush(self):
        with open(self.path,'a') as f:
            for rec in self.new: f.write(json.dumps(rec,default=str)+'\n')
def latest_by_key(path):
    """Current version of every key, voided keys removed."""
    out={}
    for l in open(path):
        try: rec=json.loads(l); out[rec['key']]=rec
        except Exception: pass
    return {k:v for k,v in out.items() if v.get('type') not in ('revision_void','revision_held')}

# ---------- trend_daily_v1 R3 ----------
R3='trend_daily_v1_R3'; MAX_VOIDS_PER_RUN=20
def _sess(d): return f"session opening {pd.Timestamp(d).date()} 18:00 ET"
def log_trend(rlog,notify,problems,SS,run_fn,SD):
    """SS: {root: continuous series}. run_fn(S,root)->(trades,events,state). Writes entry/exit/roll events, then a signal (and, while a
    shadow position is open, a mark) for EVERY completed bar at or after SD: bars missed on earlier runs are backfilled (backfill=True),
    a changed value becomes a revision line, and a logged label the recomputed series no longer contains is voided. Prefix runs are
    exact: run() uses only bars up to each bar, so run(S[:d]) is what a run on that day would have produced."""
    R=R3; cur=set(); lastbar={}
    for r,S in SS.items():
        T,E,st=run_fn(S,r); last=S.index[-1]; lastbar[r]=last
        for e in E:
            if e['date']<SD: continue
            d=str(pd.Timestamp(e['date']).date())
            if e['kind']=='entry':
                k=f"{R}|entry|{r}|{d}"; cur.add(k)
                if rlog.add(k,revisable=True,rule=R,type='entry',instrument=r,session_label=d,session=_sess(d),side=e['side'],
                            inherited=e['inherited'],fill_raw=e['entry_raw'],contract=e['entry_tk']) and 'revision' not in rlog.latest[k]:
                    notify.append(f"Trend baseline opened {'long' if e['side']>0 else 'short'} {r} at {e['entry_raw']} ({e['entry_tk']})"+(" (took over the rule's existing position)" if e['inherited'] else ""))
            elif e['kind']=='exit':
                if e['inherited'] is False and pd.Timestamp(e['entry'])<SD: continue
                k=f"{R}|exit|{r}|{d}"; cur.add(k)
                if rlog.add(k,revisable=True,rule=R,type='exit',instrument=r,session_label=d,session=_sess(d),side=e['side'],why=e['why'],
                            entry_label=e['entry'],fill_raw=e['exit_raw'],contract=e['exit_tk'],net_after_costs=e['net'],rolls=e['rolls']) and 'revision' not in rlog.latest[k]:
                    notify.append(f"Trend baseline closed {r} ({e['why']}): {'+' if e['net']>=0 else '-'}${abs(e['net']):,.2f} after costs")
            elif e['kind']=='roll':
                k=f"{R}|roll|{r}|{d}"; cur.add(k)
                rlog.add(k,revisable=True,rule=R,type='roll',instrument=r,session_label=d,to_contract=e['to_tk'])
        for d in S.index[S.index>=SD]:
            s=st if d==last else run_fn(S.loc[:d],r)[2]; ld=s['last_bar']; bf=d!=last
            k=f"{R}|signal|{r}|{ld}"; cur.add(k)
            rlog.add(k,revisable=True,backfill=bf,rule=R,type='signal',instrument=r,bar_label=ld,bar=f"session opened {ld} 18:00 ET (completed)",contract=s['tk'],close_raw=s['close_raw'],
                     signal=s['signal_today'],rule_position=s['pos'],stopped_flat_until_flip=s['stopped_sig'] or None,pending_next_open=s['pending_next_open'],
                     stop_next_session_raw=s.get('stop_next_raw'))
            if s['pos'] and pd.Timestamp(s['entry'])>=SD:
                k=f"{R}|mark|{r}|{ld}"; cur.add(k)
                rlog.add(k,revisable=True,backfill=bf,rule=R,type='mark',instrument=r,bar_label=ld,side=s['pos'],entry_raw=s['entry_raw'],close_raw=s['close_raw'],
                         mark_net_after_costs=s['mark_net'],stop_next_session_raw=s['stop_next_raw'])
    # withdraw logged records the recomputed series no longer produces (only inside the date range the data covers)
    gone=[]
    for k,rec in rlog.latest.items():
        if rec.get('rule')!=R or rec.get('type') not in ('entry','exit','roll','signal','mark') or k in cur: continue
        lab=rec.get('bar_label') or rec.get('session_label'); r=rec.get('instrument')
        if r in lastbar and lab and pd.Timestamp(SD)<=pd.Timestamp(lab)<=lastbar[r]: gone.append((k,lab))
    if len(gone)>MAX_VOIDS_PER_RUN:
        problems.append(f"{len(gone)} trend log records no longer match the recomputed series; not voided automatically (limit {MAX_VOIDS_PER_RUN}), check the bar data")
    else:
        for k,lab in gone: rlog.void(k,f"label {lab} is not in the recomputed completed-bar series")
    for h in rlog.held:
        problems.append(f"HELD price revision {h['held_key']} (label {h['label']}): "+'; '.join(f"{k} logged {v['logged']} vs recomputed {v['recomputed']}" for k,v in h['changed'].items()))
    if rlog.revised or rlog.voided or rlog.held:
        notify.append(f"Shadow log corrections this run: {rlog.revised} revised, {rlog.voided} voided, {len(rlog.held)} held (revision lines, nothing rewritten)")
