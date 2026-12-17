# Shadow tracker for FROZEN_RULES_R3 (trend_daily_v1, sha256 5b00285c...). Logic copied from ../test_r3.py cont()/run()
# unchanged, except: (1) no window end, (2) positions open at the shadow start are taken over at the shadow start open
# (fresh shadow entry price, rule's own trailing-stop anchor kept), (3) only events on/after SHADOW_START are reported.
# AFS-0861 (2026-12-13, Imani approved) changes to the frozen copy, no change to signal / ATR stop / costs:
#  (a) cont() never rolls backward to an older expiry (FROZEN_RULES_R3 "roll forward only"): when the current contract has no bar and
#      the only candidates are older, the day is skipped; (b) stale repeat bars (a contract's row identical in o/h/l/c/v to its own
#      previous row) are dropped at load; (c) the completed-bar cutoff is the 17:00 ET session close, not the calendar date;
#  (d) cont() takes an optional frame so tests can feed synthetic bars. Old sha256 92a666ea...37973.
import pandas as pd,numpy as np,json,sys
SPEC={'MNQ':(2,.25),'MES':(5,.25),'M2K':(5,.1),'MGC':(10,.1),'MCL':(100,.01)}
MC='FGHJKMNQUVXZ'; COM=1.48
SHADOW_START=pd.Timestamp('2026-10-12')  # Polygon daily bar label = session open date (6 PM ET); bar 2026-10-12 = session opening Mon Oct 12 18:00 ET
def order(tk): return (int(tk[-1]),MC.index(tk[-2]))
old=pd.read_csv('../daily_r3.csv'); new=pd.read_csv('data/daily_shadow.csv')
for X in (old,new): X['date']=pd.to_datetime(X.ts,unit='ns').dt.normalize()
old=old[old.date<'2025-11-01']; new=new[new.date>='2025-11-01']
D=pd.concat([old,new]).drop_duplicates(['tk','date'],keep='last')
import datetime,zoneinfo
ET=zoneinfo.ZoneInfo('America/New_York'); SESSION_CLOSE_HOUR=17
def drop_stale_repeats(df):
    """Drop a contract's bar when o,h,l,c,v all equal that same contract's previous bar (a stale copy, e.g. MGCZ6 2026-12-04 repeats 12-03)."""
    if not len(df): return df
    df=df.reset_index(drop=True); s=df.sort_values(['tk','date']); same=(s[['o','h','l','c','v']]==s.groupby('tk')[['o','h','l','c','v']].shift()).all(axis=1)
    return df[~same.reindex(df.index,fill_value=False)]
# ---- CME holiday / early-close calendar (QA AFS-0865) ----
# Source: CME Group "Holiday and Trading Hours", https://www.cmegroup.com/trading-hours.html (read 2026-12-13): the 2026 and 2027
# "CME Globex Trading Schedule" tables and the "Holiday Notes" (trade-date booking). Only dates that page states are listed.
# HOLIDAY_SESSIONS: label d (session-open date) -> the date whose 17:00 ET close ends that bar, for sessions CME books under a later trade
# date or closes early. Completion is taken as 17:00 ET on that date even when the exchange closes earlier that day (conservative: never earlier).
HOLIDAY_SESSIONS={
    '2026-11-25':'2026-11-27',  # Thanksgiving 2026: orders after the Wed 11-25 pre-open are for trade date Fri 11-27 (no 11-26 label)
    '2026-12-23':'2026-12-24',  # Christmas 2026: orders after the Wed 12-23 pre-open are for trade date Thu 12-24 (early close)
    '2026-12-30':'2026-12-31',  # New Year 2027: orders after the Wed 12-30 pre-open are for trade date Thu 12-31
    '2027-01-17':'2027-01-19',  # MLK 2027: after the Sun 1-17 pre-open -> trade date Tue 1-19
    '2027-02-14':'2027-02-16',  # Presidents Day 2027: after the Sun 2-14 pre-open -> trade date Tue 2-16
    '2027-05-30':'2027-06-01',  # Memorial Day 2027: after the Sun 5-30 pre-open -> trade date Tue 6-1
    '2027-07-04':'2027-07-06',  # Independence Day 2027: after the Sun 7-4 pre-open -> trade date Tue 7-6
    '2027-09-05':'2027-09-07',  # Labor Day 2027: after the Sun 9-5 pre-open -> trade date Tue 9-7
    '2027-11-24':'2027-11-26',  # Thanksgiving 2027: after the Wed 11-24 pre-open -> trade date Fri 11-26
    '2027-12-22':'2027-12-23',  # Christmas 2027: after the Wed 12-22 pre-open -> trade date Thu 12-23 (early close)
    '2027-12-30':'2027-12-31',  # New Year 2028: after the Thu 12-30 pre-open -> trade date Fri 12-31
}
# CLOSED_TRADE_DATES: dates with no trading for that trade date; a bar carrying such a label is not a session and is dropped.
CLOSED_TRADE_DATES={'2027-03-26':'Good Friday 2027: no trading for the Friday 3-26 trade date',
                    '2027-12-24':'Christmas 2027: Friday 12-24 trade date'}
HOLIDAY_CALENDAR_VERIFIED_THROUGH=pd.Timestamp('2027-12-31')  # last date covered by the CME 2027 schedule on that page
HOLIDAY_PROBLEMS=[]
def _close_time(day): return pd.Timestamp(day)+pd.Timedelta(hours=SESSION_CLOSE_HOUR)
def label_complete_at(label):
    """ET wall-clock time at which the bar labeled label is complete (naive ET)."""
    label=pd.Timestamp(label).normalize()
    end=HOLIDAY_SESSIONS.get(str(label.date()))
    if end is not None: return _close_time(pd.Timestamp(end))
    nxt=label+pd.Timedelta(days=1)
    while nxt.weekday()>=5: nxt+=pd.Timedelta(days=1)   # Sunday label: session closes Monday 17:00 ET
    return _close_time(nxt)
def bar_cutoff(now=None):
    """First bar label NOT yet complete. A daily bar labeled d is the session that opens d 18:00 ET and normally closes d+1 17:00 ET, so it is
    complete only at or after 17:00 ET on d+1. Before 17:00 ET today the newest complete label is two days back (the one that closes today).
    Holiday sessions (HOLIDAY_SESSIONS) complete only at 17:00 ET on their trade-date close. Past HOLIDAY_CALENDAR_VERIFIED_THROUGH the
    calendar is unknown: fail safe by also holding back the newest label, and record a problem."""
    now=datetime.datetime.now(ET) if now is None else now.astimezone(ET)
    now_naive=pd.Timestamp(now.replace(tzinfo=None)); today=pd.Timestamp(now.date())
    c=today+pd.Timedelta(days=1)
    while c>today-pd.Timedelta(days=15) and label_complete_at(c-pd.Timedelta(days=1))>now_naive: c-=pd.Timedelta(days=1)
    if today>HOLIDAY_CALENDAR_VERIFIED_THROUGH:
        msg=(f"CME holiday calendar verified only through {HOLIDAY_CALENDAR_VERIFIED_THROUGH.date()}; newest bar held back until the "
             "calendar is extended from cmegroup.com")
        if msg not in HOLIDAY_PROBLEMS: HOLIDAY_PROBLEMS.append(msg)
        c=min(c,today-pd.Timedelta(days=1))
    return c
def drop_closed_trade_dates(df):
    """Drop bars labeled with a trade date CME lists as closed (they are not sessions)."""
    if not len(df): return df
    bad=df.date.dt.strftime('%Y-%m-%d').isin(CLOSED_TRADE_DATES)
    for d in sorted(set(df.date[bad].dt.strftime('%Y-%m-%d'))):
        msg=f"bar labeled {d} dropped: {CLOSED_TRADE_DATES[d]}"
        if msg not in HOLIDAY_PROBLEMS: HOLIDAY_PROBLEMS.append(msg)
    return df[~bad]
def complete_bars(df,now=None): return df[df.date<bar_cutoff(now)]
RUN_DATE=pd.Timestamp(datetime.datetime.now(ET).date())
D=complete_bars(drop_closed_trade_dates(drop_stale_repeats(D)))  # drop sessions that have not reached their close (17:00 ET, holiday-aware)
CONT_PROBLEMS=[]  # roll adjustments that could not be computed (fail closed); shadow_daily.py logs them as problems
def _last_valid_before(col,i):
    """Last non-NaN value of a contract column strictly before row i, or None."""
    v=col.iloc[:i].dropna(); return None if not len(v) else float(v.iloc[-1])
def cont(r,frame=None):
    g=(D if frame is None else frame); g=g[g.root==r]; P=g.pivot_table(index='date',columns='tk',values=['o','h','l','c','v'])
    dates=P.index; cur=None; rows=[]
    for i,dt in enumerate(dates):
        if i==0: continue
        pv=P['v'].iloc[i-1].dropna(); avail=P['c'].iloc[i].dropna().index
        cand=[t for t in pv.sort_values(ascending=False).index if t in avail]
        if not cand: continue
        best=cand[0]
        if cur is None or (order(best)>order(cur)): new_=best
        elif cur in avail: new_=cur
        else: continue  # only older contracts have a bar: never roll back, skip the day
        rolled = cur is not None and new_!=cur
        diff = (P['c'][new_].iloc[i-1]-P['c'][cur].iloc[i-1]) if rolled else 0.0
        if rolled and np.isnan(diff): diff=P['o'][new_].iloc[i]-P['c'][cur].iloc[i-1]
        if rolled and np.isnan(diff):
            # A skipped day (current contract had no bar) leaves row i-1 empty for cur. Use cur's last valid close before today,
            # against the new contract's close on the same day (or its open today if the new contract has no bar that day).
            base=_last_valid_before(P['c'][cur],i)
            if base is not None:
                j=P['c'][cur].iloc[:i].last_valid_index(); jpos=P.index.get_loc(j)
                other=P['c'][new_].iloc[jpos]
                if np.isnan(other): other=P['o'][new_].iloc[i]
                diff=other-base
        if rolled and np.isnan(diff):
            # fail closed: no valid adjustment. Refuse the roll; stay on cur if it traded today, else skip the day. Never use 0.
            CONT_PROBLEMS.append(f"{r} {dt.date()}: roll {cur}->{new_} refused, no valid prior close to adjust the roll gap")
            if cur in avail: new_=cur; rolled=False; diff=0.0
            else: continue
        cur=new_
        rows.append(dict(date=dt,tk=cur,o=P['o'][cur].iloc[i],h=P['h'][cur].iloc[i],l=P['l'][cur].iloc[i],c=P['c'][cur].iloc[i],roll=rolled,diff=diff,
                         ro=P['o'][cur].iloc[i],rc=P['c'][cur].iloc[i]))
    S=pd.DataFrame(rows).set_index('date')
    if S['diff'].isna().any(): raise ValueError(f"{r}: NaN roll adjustment; refusing to treat it as 0")
    adj=S['diff'][::-1].cumsum()[::-1].shift(-1).fillna(0)
    if adj.isna().any(): raise ValueError(f"{r}: NaN back-adjustment")
    for k in 'ohlc': S[k]=S[k]+adj
    S['adj']=adj
    return S
def run(S,r):
    pv,tk=SPEC[r]; sl=2*tk
    tr=np.maximum(S.h-S.l,np.maximum(abs(S.h-S.c.shift()),abs(S.l-S.c.shift())))
    atr=tr.rolling(20).mean().shift(1); sig=np.sign(S.c-S.c.shift(100))
    idx=list(S.index); pos=0; ent=None; trades=[]; ev=[]; stopped_sig=0; ext=None
    def close(i,px,why):
        nonlocal pos
        pnl=(pos*(px-pos*sl-ent['px'])*pv-COM*2) - ent['rolls']*(COM*2+2*sl*pv)
        t=dict(root=r,entry=str(ent['d'].date()),exit=str(idx[i].date()),side=pos,net=round(pnl,2),why=why,inherited=ent.get('inh',False),
               entry_raw=ent['raw'],entry_tk=ent['tk'],exit_raw=round(px-S.adj.iloc[i],4),exit_tk=S.tk.iloc[i],rolls=ent['rolls'])
        trades.append(t); ev.append(dict(kind='exit',date=idx[i],**t)); pos=0
    for i in range(1,len(idx)):
        d=idx[i]; row=S.iloc[i]
        s=sig.iloc[i-1]; a=atr.iloc[i-1]
        if np.isnan(s) or np.isnan(a): continue
        if pos and d>=SHADOW_START and ent['d']<SHADOW_START and s!=-pos:   # take over open rule position at shadow start open
            ent=dict(d=d,i=i,px=row.o+pos*sl,risk=3*a*pv,rolls=0,inh=True,raw=round(row.ro+pos*sl,4),tk=row.tk)
            ev.append(dict(kind='entry',date=d,root=r,side=pos,inherited=True,entry_raw=ent['raw'],entry_tk=row.tk))
        if pos and s==-pos: close(i,row.o,'flip')
        if not pos and s!=0 and s!=stopped_sig:
            pos=int(s); ent=dict(d=d,i=i,px=row.o+pos*sl,risk=3*a*pv,rolls=0,raw=round(row.ro+pos*sl,4),tk=row.tk); ext=row.o; stopped_sig=0
            ev.append(dict(kind='entry',date=d,root=r,side=pos,inherited=False,entry_raw=ent['raw'],entry_tk=row.tk))
        if pos:
            if row.roll and i!=ent['i']: ent['rolls']+=1; ev.append(dict(kind='roll',date=d,root=r,to_tk=row.tk))
            st=ext-pos*3*a
            if (pos>0 and row.l<=st) or (pos<0 and row.h>=st):
                px=min(row.o,st) if pos>0 else max(row.o,st)
                stopped_sig=pos; close(i,px,'stop'); continue
            ext=max(ext,row.c) if pos>0 else min(ext,row.c)
        if s!=stopped_sig and stopped_sig and s!=0: stopped_sig=0 if s==-stopped_sig else stopped_sig
    L=len(idx)-1; last=S.iloc[L]; sl_=sl
    st=dict(root=r,last_bar=str(idx[L].date()),tk=last.tk,close_raw=float(last.rc),signal_today=int(sig.iloc[L]) if not np.isnan(sig.iloc[L]) else None,
            pos=pos,stopped_sig=int(stopped_sig))
    if pos:
        mark=(pos*(last.c-pos*sl_-ent['px'])*pv-COM*2) - ent['rolls']*(COM*2+2*sl_*pv)
        stop_next=ext-pos*3*atr.iloc[L]
        st.update(entry=str(ent['d'].date()),entry_raw=ent['raw'],entry_tk=ent['tk'],inherited=ent.get('inh',False),mark_net=round(float(mark),2),
                  stop_next_raw=round(float(stop_next-S.adj.iloc[L]),4),trail_anchor_raw=round(float(ext-S.adj.iloc[L]),4))
    s=st['signal_today']
    if pos and s==-pos: st['pending_next_open']='flip to %+d'%s
    elif pos and idx[L]<SHADOW_START: st['pending_next_open']='take over %+d at shadow start open'%pos
    elif not pos and s not in (0,None) and s!=stopped_sig: st['pending_next_open']='enter %+d'%s
    else: st['pending_next_open']=None
    return trades,ev,st
if __name__=='__main__':
    out={}
    for r in SPEC:
        S=cont(r); T,E,st=run(S,r)
        out[r]=dict(state=st,shadow_trades=[t for t in T if pd.Timestamp(t['entry'])>=SHADOW_START or t['inherited']],
                    shadow_events=[{**e,'date':str(e['date'].date())} for e in E if e['date']>=SHADOW_START])  # pre-start replay is used only to set rule state; no pre-start results kept (MNQ data seal)
    json.dump(out,open('data/trend_state_latest.json','w'),indent=1,default=str)
    print(json.dumps({r:v['state'] for r,v in out.items()},indent=1,default=str))
