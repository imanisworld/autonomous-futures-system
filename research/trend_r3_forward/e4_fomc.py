# E4 FOMC first-15m follow, shadow (LOG ONLY). Rule text: ../events/FROZEN_EVENTS.md E4 (hash-checked by shadow_daily.py).
# Logic mirrors ../events/eval_events.py trade() E4 branch line for line; this file only adds forward data fetching.
# Data: Polygon futures 5min front contract (primary, free tier works as of 2026-10-19); Yahoo MNQ=F/MES=F/M2K=F 5m fallback.
# MNQ data seal: only fetches bars from 25 days before an FOMC day that is >= today (forward use); never replays history.
import os,time,datetime,numpy as np,pandas as pd
SPEC={'MNQ':(2,.25),'MES':(5,.25),'M2K':(5,.1)}; COM=1.48; ROOTS=['MES','MNQ','M2K']
MC='FGHJKMNQUVXZ'
def front(day):
    """Quarterly equity front month; rolls on the Thursday 8 days before the 3rd-Friday expiry (CME equity roll convention)."""
    d=pd.Timestamp(day).date(); y,m=d.year,d.month
    while True:
        if m in (3,6,9,12):
            f=datetime.date(y,m,1); f+=datetime.timedelta(days=(4-f.weekday())%7+14); roll=f-datetime.timedelta(days=8)
            if d<roll: return f"{MC[m-1]}{y%10}"
        m+=1
        if m>12: y,m=y+1,1
def fetch_polygon(root,day):
    import httpx
    H={"Authorization":f"Bearer {os.environ['POLYGON_API_KEY']}"}; tk=root+front(day)
    start=(pd.Timestamp(day)-pd.Timedelta(days=25)).date().isoformat(); end=(pd.Timestamp(day)+pd.Timedelta(days=1)).date().isoformat()
    url=f"https://api.polygon.io/futures/v1/aggs/{tk}"; p={"resolution":"5min","window_start.gte":start,"window_start.lt":end,"limit":5000}; rows=[]
    while url:
        for a in range(6):
            r=httpx.get(url,params=p,headers=H,timeout=30)
            if r.status_code!=429: break
            time.sleep(20)
        r.raise_for_status(); j=r.json()
        rows+=[[x['window_start'],x['open'],x['high'],x['low'],x['close']] for x in j.get('results') or []]
        url=j.get('next_url'); p=None; time.sleep(13)
    d=pd.DataFrame(rows,columns=['ts','o','h','l','c'])
    d['t']=pd.to_datetime(d.ts,unit='ns',utc=True).dt.tz_convert('America/New_York').dt.tz_localize(None)
    return d.drop(columns='ts'),f"polygon:{tk}"
def fetch_yahoo(root,day):
    import yfinance as yf
    s={'MNQ':'MNQ=F','MES':'MES=F','M2K':'M2K=F'}[root]
    x=yf.download(s,start=(pd.Timestamp(day)-pd.Timedelta(days=25)).date(),end=(pd.Timestamp(day)+pd.Timedelta(days=1)).date(),interval='5m',prepost=True,progress=False,auto_adjust=False)
    if x.columns.nlevels>1: x.columns=x.columns.get_level_values(0)
    d=pd.DataFrame({'t':x.index.tz_convert('America/New_York').tz_localize(None),'o':x.Open.values,'h':x.High.values,'l':x.Low.values,'c':x.Close.values})
    return d,f"yahoo:{s}"
def get_bars(root,day):
    errs=[]
    for f in (fetch_polygon,fetch_yahoo):
        try:
            d,src=f(root,day)
            if len(d) and (d.t==pd.Timestamp(day)+pd.Timedelta(hours=15,minutes=55)).any(): return d,src,errs
            errs.append(f"{f.__name__}: no 15:55 ET bar for {day} (newest {d.t.max() if len(d) else None})")
        except Exception as e: errs.append(f"{f.__name__}: {type(e).__name__}")
    return None,None,errs
def e4(b,root,day):
    """b: 5m bars, columns t (naive ET, bar start),o,h,l,c. Returns trade dict or dict(skip=reason)."""
    pv,tk=SPEC[root]; sl=3*tk; day=pd.Timestamp(day).normalize()
    b=b.sort_values('t').drop_duplicates('t').set_index('t'); hm=b.index.hour*60+b.index.minute
    rth=b[(hm>=570)&(hm<960)&(b.index<day)]; rng=rth.groupby(rth.index.date).apply(lambda g:g.h.max()-g.l.min())
    if len(rng)<14: return dict(skip=f"atr: only {len(rng)} prior RTH sessions")
    a=float(rng.iloc[-14:].mean())
    def at(t): return b.index.get_indexer([t])[0] if t in b.index else -1
    o,h,l,c=b.o.values,b.h.values,b.l.values,b.c.values
    t0=day+pd.Timedelta(hours=14); i00=at(t0); i0=at(t0+pd.Timedelta(minutes=15)); i1=at(day+pd.Timedelta(hours=15,minutes=55))
    if min(i00,i0,i1)<0: return dict(skip="missing 14:00/14:15/15:55 bar")
    m=o[i0]-o[i00]
    if m==0: return dict(skip="no move 14:00->14:15")
    side=int(np.sign(m)); fill=o[i0]+side*sl; stp=fill-side*0.5*a; px=None; why='close_15:55'
    for k in range(i0,i1+1):
        if (side>0 and l[k]<=stp) or (side<0 and h[k]>=stp):
            px=(min(o[k],stp) if side>0 else max(o[k],stp)) if k>i0 else stp; px-=side*sl; why=f"stop@{b.index[k].strftime('%H:%M')}"; break
    if px is None: px=c[i1]-side*sl
    return dict(side=side,atr=round(a,4),entry_ref_14_00=float(o[i00]),entry_open_14_15=float(o[i0]),fill=float(fill),stop=float(stp),
                exit_px=float(px),why=why,net_after_costs=round(float(side*(px-fill)*pv-2*COM),2),risk=round(float(side*(fill-stp)*pv),2))
def run_day(day,fomc_days,add,notify,problems,fetch=get_bars,now=None):
    """Called by shadow_daily.py. Logs skip on non-FOMC days; on FOMC days after 16:05 ET logs entry+exit per root."""
    day=str(day); R='E4_fomc_follow'
    if day not in fomc_days: add(f"{R}|skip|{day}",rule=R,type='skip',date=day,reason='not an FOMC day'); return
    now=now or datetime.datetime.now()
    if (now.hour*60+now.minute)<16*60+5: problems.append(f"E4: FOMC day {day} but run before 16:05 ET; re-run after close"); return
    for r in ROOTS:
        b,src,errs=fetch(r,day)
        if b is None: problems.append(f"E4 {r} {day}: no 5m data ({'; '.join(errs)})"); continue
        x=e4(b,r,day)
        if 'skip' in x: add(f"{R}|skip|{r}|{day}",rule=R,type='skip',instrument=r,date=day,reason=x['skip'],source=src); continue
        w_in=add(f"{R}|entry|{r}|{day}",rule=R,type='entry',instrument=r,date=day,time_et='14:15',side=x['side'],fill=x['fill'],stop=x['stop'],atr=x['atr'],source=src)
        w_out=add(f"{R}|exit|{r}|{day}",rule=R,type='exit',instrument=r,date=day,why=x['why'],fill=x['exit_px'],net_after_costs=x['net_after_costs'],risk=x['risk'],source=src,fallback_errors=errs or None)
        if not (w_in or w_out): continue   # already logged, or held by the log: do not notify a trade that was not written this run
        notify.append(f"FOMC rule {r}: {'long' if x['side']>0 else 'short'} at 14:15, exit {x['why']}, {'+' if x['net_after_costs']>=0 else '-'}${abs(x['net_after_costs']):,.2f} after costs ({src})")
