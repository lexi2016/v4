"""Only the current HK native lot, with no implication of verified adjustment."""
from source import *
import numpy as np, pandas as pd
import sys,struct,collections

from dateutil.relativedelta import relativedelta

UNKNOWN='UNKNOWN'
def checked(path,h):
    assert sha(path.read_bytes())==h
def bind():
    z=Path(os.environ['ZGE']);clk=Path(os.environ['CLOCK'])
    checked(z/'rules.py','ccb1902b58d19ff8aa583b7fc4dc4cc44e5df33027b0caecbf5bb6f3032dcc0b')
    checked(clk/'clocks.py','1b31976ab264915c075ae440ea6abe5418aa21bca9e6fe6fcf261f58e99a2c20')
    checked(clk/'p1.py','1d452ae7e620944e553338c07ebd1a3d7ae85c2b373cedcf3a2b0434889bfd2d')
    sys.path[:0]=[str(z),str(clk)]
    import rules,clocks
    assert Path(rules.__file__).resolve()==(z/'rules.py').resolve()
    clocks.unit()
    return rules,clocks

rules,clocks=bind()
v=Path(os.environ['V']);root=Path(os.environ['P']).parent/'research_panel_daily/hk_tdx'
ptr=doc(v/'panel_latest.json');mf=doc(v/ptr['manifest_relative'])
assert mf['panel_max_date']=='20261211' and mf['panel_sha256']=='473010756056a827eaf89aa1f4c99e49c5e576010c0df46b5ce01c21452c6e37'
source={i['source_relative']:i for i in mf['native_observation']['source_files']}
sessions=[int(x.replace('-','')) for x in doc(Path(os.environ['H'])/'app/hkex_sessions_2026_2027.json')['session_dates'] if '2026-01-01'<=x<='2026-12-11']
ev=doc(Path('evidence/events.json'));sfc=doc(Path('evidence/sfc.json'))
ipo=doc(Path('evidence/ipo.json'));alias=doc(Path('evidence/alias.json'))
lock_dates={'03881':'18','06675':'16','02335':'23','06067':'22','02635':'22','02661':'23','01956':'26','09630':'25','03661':'25','06106':'24'}
def bars(r):
    k='vipdoc/ds/lday/71#'+r['code'][3:]+'.day'
    path=root/k
    assert path.stat().st_size==source[k]['size_bytes']<=81*32 and not path.is_symlink()
    with path.open('rb',buffering=0) as f:
        for i in range(0,path.stat().st_size,32):
            f.seek(i)
            assert 20260101<=int.from_bytes(f.read(4),'little')<=20261211
    b=path.read_bytes();assert sha(b)==source[k]['sha256']
    rows=list(struct.iter_unpack('<IfffffII',b))
    days=[x[0] for x in rows]
    assert days==sorted(set(days)) and days[-1]==sessions[-1] and set(days)<=set(sessions)
    assert abs(rows[-1][4]-float(r['d1_close_hkd']))<.0001
    assert abs(rows[-2][4]-float(r['d1_prev_close_hkd']))<.0001
    a=np.array(rows);o,h,l,c=np.round(a[:,1:5].T,3);vol=a[:,6]
    assert np.all((h>=np.maximum(o,c))&(l<=np.minimum(o,c))&(l>0)&(vol>0))
    return days,o,h,l,c,vol,sha(b)
def colour(c,o,days):
    ar=np.full((len(sessions),1),np.nan)
    op=ar.copy();idx=np.searchsorted(sessions,days)
    ar[idx,0]=c;op[idx,0]=o
    valid=np.isfinite(ar)
    valid[1:] &= ~((abs(ar[1:]/ar[:-1]-1)>=.3-1e-10)|(abs(op[1:]/ar[:-1]-1)>=.3-1e-10))
    def run(n):
        s,f=[clocks.sortino(ar[:n],valid[:n],h) for h in [60,15]]
        return clocks.masks(s,f)[1][:,0]
    with np.errstate(invalid='ignore',divide='ignore'):
        p=run(len(ar));assert all(np.array_equal(run(j),p[:j]) for j in range(len(ar)-5,len(ar)))
    col=[];length=0
    for valid_bar,label in zip(valid[:,0],p):
        length=length+1 if valid_bar else 0
        col.append('黄绿橙红'[label] if label>=0 else UNKNOWN)
    flips=[str(sessions[t])+':'+col[t-1]+'→'+col[t] for t in range(len(col)-5,len(col)) if (col[t-1],col[t]) in [('红','黄'),('黄','绿')]]
    return col[-6:],col[-1],('|'.join(flips) or ('未见' if UNKNOWN not in col[-6:] else UNKNOWN)),length
def compute(r):
    code=r['code'][3:];issuer=alias['parent'] if code==alias['code'] else code
    days,o,h,l,c,vol,hashval=bars(r)
    n=len(days);tail=0
    for x,y in zip(days[::-1],sessions[::-1]):
        if x!=y:break
        tail+=1
    path6,col,flips,streak=colour(c,o,days)
    with np.errstate(invalid='ignore',divide='ignore'):
        white,yellow,ma20,ma5,k,d,j=rules.indicators(h,l,c,vol)
        sig=rules.key_signals(o,h,l,c,vol,white,yellow,ma20,ma5)[6]
    assert not np.isfinite(yellow[-1])
    wrn=[];raw=[];checks=0
    for i in range(max(n-10,20),n):
        if i<n-tail+20:continue
        checks+=1
        op,hi,cl,pc=[int(round(x*1000)) for x in [o[i],h[i],c[i],c[i-1]]]
        cond=[a for a,yes in [('收阴',cl<op),('长上影',2*(hi-max(op,cl))>3*abs(cl-op)),('涨幅<1%',100*cl<101*pc)] if yes]
        den=int(vol[i-20:i].sum())
        if 20*int(vol[i])>=2*den and cond:wrn.append(f'{days[i]} {20*vol[i]/den:.2f}x '+','.join(cond))
    for i in range(max(n-5,1),n):
        if i<n-tail+1:continue
        if c[i]<o[i] and c[i-1]>o[i-1] and o[i]>=c[i-1] and c[i]<=o[i-1]:raw.append(str(days[i])+' 阴包阳')
        if i>=n-tail+19 and sig[i]:raw.append(str(days[i])+' HK048高位天量')
    sfc_hits=[a for a in sfc['matches'] if a[0]==issuer]
    listed=ipo.get(issuer)
    cliff='未落窗口' if listed else UNKNOWN
    url='';last='';kind=''
    if listed:
        for months in (6,12):
            anniversary=dt.date.fromisoformat(listed)+relativedelta(months=months)
            if '2026-12-14'<=str(anniversary)<='2026-12-28':
                q=doc(Path('evidence/locks')/(issuer+'.json'))
                assert q['ipo']==listed and q['anniversary']==[months,str(anniversary)]
                pdf=q['pdfs'][0];url=pdf['url'];text=' '.join(pdf['excerpts'])
                if issuer in lock_dates:
                    day=lock_dates[issuer];assert re.search(day+' December 2026|December '+day+', 2026',text,re.I)
                    last='2026-12-'+day
                    kind=f'{months}M';cliff='公告限售期节点'
                else:
                    assert issuer=='02272' and 'June 25, 2027' in text
                    cliff='6M未证实；已见2027-06-25限售期末'
    events=ev['events'].get(issuer,[]);notes=ev['news'].get(issuer,[])
    v5='|'.join(x['signal'] for x in events) or (UNKNOWN if issuer in ev['unknown'] else '窗口内未见强线索')
    reasons=[]
    if sfc_hits:reasons.append('SFC名单')
    if last:reasons.append('14日限售节点')
    if wrn:reasons.append('原价异常量')
    if raw:reasons.append('原价形态警报')
    if not reasons:reasons.append('数据不足')
    def val(x):return round(float(x),4) if np.isfinite(x) else UNKNOWN
    pct=100*(c[-1]/c[-2]-1)
    return dict(rank=int(r['rank']),code=r['code'],name=r['name'],issuer='HK.'+issuer,tier='X',primary=reasons[0],
        all_flags='|'.join(reasons+['QFQ未核','严格四色及七型S1未核']),signal_date='20261211',target='20261214',
        close_raw=c[-1],change_raw_pct=val(pct),first_day=days[0],bars=n,continuous=tail,valid_clock_streak=streak,
        QFQ=UNKNOWN,QGQM_V3=UNKNOWN,B1=UNKNOWN,S1_today=UNKNOWN,S1_5d=UNKNOWN,white_qfq=UNKNOWN,yellow_qfq=UNKNOWN,
        DIF_qfq=UNKNOWN,J_qfq=UNKNOWN,deviation_qfq=UNKNOWN,turn_5d_qfq=UNKNOWN,
        HK_P1_raw=col,raw_path6="|".join(path6),turn5_raw=flips,white_raw=val(white[-1]) if tail>=10 else UNKNOWN,
        DIF_raw=val(pd.Series(c).ewm(span=12,adjust=False).mean().iloc[-1]-pd.Series(c).ewm(span=26,adjust=False).mean().iloc[-1]) if tail>=26 else UNKNOWN,
        J_raw=val(j[-1]) if tail>=9 else UNKNOWN,vol_prev=val(vol[-1]/vol[-2]) if tail>=2 else UNKNOWN,
        shrink_low_J_raw=('是' if vol[-1]<=.82*vol[-2] and j[-1]<=25 else '否') if tail>=9 else UNKNOWN,
        green_wait_raw=('是' if col=='绿' and j[-1]>25 else '否') if col!=UNKNOWN and tail>=9 else UNKNOWN,
        vol20_raw=val(vol[-1]/vol[-21:-1].mean()) if tail>=21 else UNKNOWN,volume_days_checked=checks,
        vol_veto_raw='|'.join(wrn) or ('未见' if checks==10 else UNKNOWN),shape5_raw='|'.join(raw) or UNKNOWN,

        ipo=listed or UNKNOWN,cliff=cliff,term=kind or 'NA',lockup_end=last or 'NA',lockup_doc=url or 'NA',
        sfc_dates='|'.join(x[1] for x in sfc_hits) or '名单未见',sfc_docs='|'.join(x[3] for x in sfc_hits) or sfc['url'],
        alias_doc=alias['url'] if issuer!=code else 'NA',V5=v5,V5_time='|'.join(x['published_at'] for x in events) or 'NA',
        V5_doc='|'.join(x['primary']['url'] for x in events) or 'NA',news_n=len(notes),
        news_titles='|'.join(x['title'] for x in notes) or 'NA',news_links='|'.join(x['url'] for x in notes) or 'NA',
        bar_sha256=hashval,mode='WATCH_ONLY / NO_GO')
if __name__=='__main__':
    rows=pool()
    for r in [rows[0],rows[38],rows[-1]]:
        t=compute(r);print(t['rank'],t['code'],t['primary'],t['bars'],flush=True)
    data=[compute(r) for r in rows]
    assert len(data)==100 and len(set(d['issuer'] for d in data))==99
    save('evidence/computed.json',data)
    for k in ['primary','HK_P1_raw','volume_days_checked','green_wait_raw','shrink_low_J_raw']:print(k,collections.Counter(x[k] for x in data))
