"""Independent arithmetic and input-log reconciliation. No market reads or strategy rerun."""
from guard import Z,SRC,sha,pd,np,write,json,inputs,CORE
from collections import Counter

def verify():
    done=json.loads((Z/'done.json').read_text())
    seal=json.loads((Z/'seal.json').read_text())
    assert sha(Z/'seal.json')==done['seal'] and sha(SRC/'PLAN.md')==seal['plan']
    for k,v in {**done['eval_source'],**seal['source']}.items():
        assert sha(SRC/k)==v
    for k,v in {**seal['files'],**{k+'.csv':v for k,v in done['hashes'].items()}}.items():
        assert sha(Z/k)==v
    approved={p.name:v for p,v in inputs.items()}
    approved[CORE.name]='9aabd24020bae1c730a49fe6909a677aaf4b37794c26f5fa408cf9e2ff9e9d1d'
    reads=Counter()
    nbytes=Counter()
    logs={}
    denied=[]
    for p in sorted(Z.glob('audit_*.json')):
        log=json.loads(p.read_text())
        if not log['files']:
            continue
        assert len(set(log['synthetic']))==10
        logs[p.name]=dict(sha256=sha(p),denied=log['denied'],files=list(log['files']),started=log['started'])
        for k,v in log['files'].items():
            assert v['opens']==1 and v['bytes']>0
            reads[k]+=v['opens']
            nbytes[k]+=v['bytes']
            if k in approved:
                assert v['sha256']==approved[k]
            if k==CORE.name:
                assert log['stage']=='evaluate' and log['started']>=seal['at']
        if '<unknown>' in log['denied']:
            assert log['stage']=='market' and len(log['files'])==3
        denied.extend(log['denied'])
    offlist=set(reads)-set(approved)
    assert not offlist and set(reads)==set(approved)
    assert set(denied)<={'market.cpython-314.pyc','ledger.cpython-314.pyc','<unknown>'}
    assert CORE.name not in seal['inputs']
    blind=[k for k in reads if any(str(y) in k for y in range(2022,2026))]
    old=[k for k in reads if '3523' in k or 'SLICE_LE' in k or any(str(y) in k for y in range(1990,2022))]
    assert not old and not blind
    def data(k):
        return pd.read_csv(Z/(k+'.csv'))
    f,u,m,day,live,core,board=[data(k) for k in ['frozen','events','metrics','daily','live','core','board']]
    assert len(day)==210 and len(core)==198 and len(board)==4200
    assert not f.duplicated(['arm','layer','day','code']).any()
    assert (f.W>=f.Y).all() and (f.max_yin_ratio<.75).all()
    assert f['rank'].between(1,10).all() and f[f.arm=='R1'].pattern.isin(['B2','B3']).all()
    assert np.array_equal(day.day.to_numpy()[f.loc[f.i.lt(210),'i'].to_numpy()-60],f.loc[f.i.lt(210),'elastic_cut'].to_numpy())
    assert set(live.watch_date)=={20261216} and set(live.day)=={20261215}
    assert np.allclose((live.price-live.support)/live.atr,live.risk_atr)
    assert (live.risk_atr.gt(0)&live.risk_atr.le(1)&live.stop.lt(live.support)).all()
    assert len(live)==20 and live.code.nunique()==11 and not live.duplicated(['arm','code']).any()
    for r in m.itertuples():
        layer=min(2,r.layer)
        g=u[(u.arm==r.arm)&u.layer.eq(layer)]
        h=g[g.status.eq('paired')]
        s=h[r.exit]
        assert len(g)==r.tickets and len(h)==r.n and s.notna().all()
        expected=s.groupby(h.day).mean()
        bm=day.set_index('day').loc[expected.index].bm
        assert np.isclose(expected.mean(),r.net_pct) and np.isclose((expected-bm).mean(),r.excess_pp)
        assert (s<=-15).sum()==r.deep_n and (s>=50).sum()==r.ge50_n and (s>=100).sum()==r.ge100_n
        if layer==2:
            assert (h.risk_open.gt(0)&h.risk_open.le(1)).all()
            assert (h.stop_raw_at_open<h.support_raw_at_open).all()
            for plan in ('E1','E2'):
                triggered=h[h[plan+'_trigger'].notna()]
                assert (triggered[plan+'_day']>triggered[plan+'_trigger']).all()
                assert (h[plan+'_day']<=h.E0_day).all()
        if r.layer==2:
            keys=set(zip(f.loc[(f.arm==r.arm)&f.layer.eq(2),'day'],f.loc[(f.arm==r.arm)&f.layer.eq(2),'code']))
            for labels in (board,core):
                assert [k in keys for k in zip(labels.day,labels.code)]==labels[r.arm].tolist()
    write('verified.json',dict(verified_outputs=8,paired=len(u[u.status.eq('paired')&u.layer.eq(2)]),
        data_processes=logs,observed_opens=dict(reads),observed_file_bytes=dict(nbytes),
        source_allowlist=approved,unexpected_inputs=sorted(offlist),blocked_probes=denied,
        old_bytes=sum(nbytes[k] for k in old),blind_bytes=sum(nbytes[k] for k in blind),
        blind_opens=sum(reads[k] for k in blind),old_opens=sum(reads[k] for k in old),
        synthetic_per_process=10,scope='Python open whitelist + exact file identity and observed file sizes, not OS-wide tracing'))
    print('PASS',reads,nbytes,denied,len(logs))

if __name__=='__main__':
    verify()
