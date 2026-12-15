"""Reuse the R08 verifier, R09G recognizers and signed A-only bar chain."""
from core import *
from types import SimpleNamespace as NS
import csv, re
from datetime import date

runtime=P.home()/'Library/Application Support/com.top200.hub.research/runtime'
pin(runtime/'a_daily_delta.py','1c2ba17ec853c886369ccd01fbf6448f6a171f7be95748d4c5d6b0cdfc182455')
pin(runtime/'dualcore_audit.py','d5abf70fe937229b9654ca3d773e44ba6a9151f6ed0837eaa00bc926cd4045b6')
sys.path.insert(0,str(runtime))
import dualcore_audit as audit
daily=audit.daily
axis=daily.sessions(daily.scheduler()[1])
days=read(U('paths.json'))['days']
days=days+[d for d in axis if d>days[-1]]
label_pins=read(G('label_inputs.json'))
def dependency(name):
    p,=[P(k) for k in label_pins if P(k).name==name]
    return pin(p,label_pins[str(p)])
def recognizers():
    stage=dependency('SHA256SUMS.txt').parent
    for line in (stage/'SHA256SUMS.txt').read_text().splitlines():
        h,p=line.split()
        pin(stage/p,h)
    sys.path.insert(0,str(stage))
    from stage4_frozen import recognize
    env=dict(globals(),DailyData=NS,recognize=recognize)
    extract(dependency('wave_theory.py'),['_find_recent_low','_count_limit_up','_calculate_red_ratio','_calculate_avg_daily_gain','_calculate_20day_gain','detect_three_waves'],env)
    extract(dependency('study.py'),['signal'],env)
    extract(G('labels.py'),['calc'],env)
    key=dict(np=np,pd=pd)
    extract(U('features.py'),['calc'],key)
    return env['calc'],key['calc']
def bars(codes,info):
    base=dependency('PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet')
    assert info['base_pins'][base.name]==pins[str(base)]
    cols='ts_code trade_date raw_open raw_high raw_low raw_close volume amount qfq_relative_factor'.split()
    filt=[('ts_code','in',list(set(codes)))]
    cut=daily.owner(daily.SRC)['base_date']
    f=pq.read_table(base,columns=cols,filters=filt+[('trade_date','>=',date(2012,1,1)),('trade_date','<=',date.fromisoformat(cut))]).to_pandas(date_as_object=False)
    f.sort_values(['ts_code','trade_date'],inplace=True)
    f['step']=f.qfq_relative_factor/f.groupby('ts_code').qfq_relative_factor.shift().fillna(f.qfq_relative_factor)
    frames=[f]
    for inc in info['increments']:
        def checked(k):
            v=inc['files'][k]
            return pin(v['path'],v['sha256'])
        q=pq.read_table(checked('base'),columns=cols,filters=filt).to_pandas(date_as_object=False)
        br=pd.read_csv(checked('bridge')).set_index('ts_code')
        assert q.trade_date.eq(pd.Timestamp(inc['date'])).all() and br.index.is_unique
        q['step']=1/q.ts_code.map(br.old_history_to_new_scale).fillna(1.)
        frames.append(q)
    f=pd.concat(frames,ignore_index=True)
    f['i']=f.trade_date.map({pd.Timestamp(d):n for n,d in enumerate(days)})
    f=f[f.volume.gt(0)&f.raw_close.gt(0)].sort_values(['ts_code','i'],ignore_index=True)
    assert f.i.notna().all() and f.step.gt(0).all() and not f.duplicated(['ts_code','i']).any()
    assert f.i.max()==days.index(info['signal_date'])
    return f
def slate(day,recovery=None):
    ymd=day.replace('-','')
    p=recovery or daily.DATA/'preselection_pools'/ymd
    stamp=daily.now()
    receipt=audit.verify(day,p,stamp,bool(recovery))
    cutoff=receipt['d1']
    root=recovery or daily.DATA/'dualcore_freeze'/ymd
    pools=read(daily.checked(receipt['index']))['frozen_sources']['pools']
    rows=[]
    for role,refs in pools.items():
        r=read(daily.checked(refs['receipt']))
        info=read(pin(root/'inputs.json',r['inputs_sha256']))
        ids=pd.read_csv(daily.checked(refs['artifact'])).ts_code.tolist()
        rows.extend(dict(leg='B' if role=='B1-60' else 'O',code=code,rank=n,date=cutoff) for n,code in enumerate(ids,1))
    chain=daily.chain(daily.SRC,cutoff,axis)
    assert info['signal_date']==cutoff and info['increments']==chain
    receipt.pop('observed_at')
    return receipt,rows,info
def cards(rows,info):
    if not rows:return []
    cutoff=info['signal_date']
    i=days.index(cutoff)
    calc,key=recognizers()
    q=bars([r['code'] for r in rows],info)
    out=[]
    for r in rows:
        f=q[q.ts_code==r['code']].reset_index(drop=True)
        assert len(f)>=6 and f.i.iloc[-1]==i and r['date']==cutoff
        z,=calc(f,[i],True)
        assert z['seen']==cutoff
        a=f['raw_open raw_high raw_low raw_close volume amount step i'.split()].to_numpy(float)
        k,j,_=key(a,len(a)-1)
        assert j<i
        phase={-1:'预热不足',0:'底部潜伏',1:'上升推进',2:'高位派发',3:'下降阴跌'}[z['stage']]
        wave=z.get('wave','无明确波型')
        if z.get('bottom'):
            wave+=' · '+z['bottom']+(' 守低' if z['held'] else ' 破低')
        balance='缩量平衡K' if z['K'] else '窄幅未缩量' if z['tight'] else '缩量不平衡' if z['shrink'] else '两项均不符'
        anchor={-2:'S1压力',-1:'放量阴线',0:'无有效锚',1:'反转或收复',2:'放量启动阳'}[k['kt']]
        if j>=0:anchor+=f" {days[j]} 距{k['age']}根"+(' 守低' if k['held'] else ' 破低')
        out.append(dict(**r,phase=phase,wave=wave,position=balance+' · '+anchor,
                        S=z['S'],W=z['W'],K=z['K'],ratio_prev=z['ratio_prev'],ratio_5=z['ratio_5']))
    return out
