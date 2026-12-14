"""Portfolio reconciliation, including initial cash, rejected signals and final marks."""
from collections import Counter, defaultdict
import json
import numpy as np
import pandas as pd
from evidence import failures
from frozen import require, account, cross


def index_trades(m, r, sleeves):
    wealth = defaultdict(lambda:1.)
    index = {}
    for t in r['completed_trades'] + r['open_positions']:
        c = t['ts_code']
        i = t['entry_bar']-1
        sl = sleeves[c]
        require(sl.entry_signal[i] and t['actions'][0]['sig_bar']==i, 'entry not T+1')
        require(all(a['exec_bar']>a['sig_bar'] for a in t['actions']), 'same day order')
        require((c,i) not in index, 'duplicate trade')
        before = wealth[c]
        if 'net_ret' in t:
            after = before*(1+t['net_ret'])
        else:
            after = (t['cash']+t['mtm_value'])/100000
        index[c,i] = dict(kind=sl.entry_type[i],date=t['entry_date'],price=t['entry_px'],
            anchor=sl.stop_anchor_px[i],buf=sl.stop_anchor_buf_pct[i],route=sl.exit_route[i],
            exit_date=t.get('exit_date','MTM'),reason=t.get('exit_reason','MTM'),
            end=t.get('exit_bar',len(m.cal)),before=before,ret=after/before-1,
            pp=(after-before)*100/len(sleeves),deferred=t.get('deferred_bars',None),
            actions=json.dumps(t['actions'],separators=(',',':')))
        wealth[c] = after
    require(abs(sum(x['pp'] for x in index.values())-100*r['total_nav_ret'])<1e-5,'cash residual')
    return index,wealth


def matrices(m, items, out):
    arms = {'A':{c:o.a for c,o in items.items()},'B':{c:cross(o.d,o.a) for c,o in items.items()},
            'C':{c:cross(o.a,o.d) for c,o in items.items()},'D':{c:o.d for c,o in items.items()},
            'P1':{c:o.p1 for c,o in items.items()}}
    indices, rejections, per_stock, results, ledgers = {},{},[],{},[]
    calendar = pd.DataFrame({'date':m.cal})
    for name, sleeves in arms.items():
        sl = list(sleeves.values())
        r = account(m,sl)
        summary = m.old._compact_ledger(r, sum(d<'2016' for d in m.cal), 'SWING')
        counts = Counter(k for s in sl for k in s.entry_type[s.entry_signal])
        ind, wealth = index_trades(m,r,sleeves)
        if name in ('A','D'):
            k = '22' if name=='A' else '25'
            ref = m.refs[k]
            original = account(m,sl,legacy=True)
            np.testing.assert_allclose(original['daily_nav'],r['daily_nav'],atol=1e-7,rtol=0)
            for key,val in ref['ledgers']['SWING'].items():
                require(summary.get(key)==val, f'{name}/{key} {summary.get(key)} vs {val}')
            require(counts==ref['signals']['by_entry'],'trigger mismatch')
            for c in items:
                expected = m.ranks[k][c]
                require(abs(wealth[c]-1-expected['sleeve_ret'])<1e-6 and
                        sum(t['ts_code']==c for t in r['completed_trades'])==expected['trades'],c)
        stress = account(m,sl,fee=50)
        calendar[name+'_nav']=r['daily_nav']
        calendar[name+'_exposure']=r['daily_gross_exposure']
        results[name]=summary|dict(nav_ret=r['total_nav_ret'],signals=sum(counts.values()),
            by_type=dict(counts),stress_ret=stress['total_nav_ret'],deferred=r['deferred_sell_bars_total'],
            rejected=r['rejected_entry_count'],fees=r['total_fees_paid'])
        indices[name]=ind
        rejections[name]={(x['ts_code'],x['sig_bar']) for x in r['rejected_entries']}
        per_stock.extend(dict(arm=name,code=c,ret=wealth[c]-1,n=sum(k==c for k,_ in ind)) for c in items)
        ledgers.extend(dict(arm=name,code=c,signal=m.cal[i],**t) for (c,i),t in ind.items())
    a,b,c,d = (results[k]['nav_ret']*100 for k in 'ABCD')
    results['change_pp']=dict(entry_first=b-a,entry_last=d-c,exit_first=c-a,exit_last=d-b,
        entry_mean=(b-a+d-c)/2,exit_mean=(c-a+d-b)/2,interaction=d-c-b+a,net=d-a)
    write(out,'stocks',per_stock)
    write(out,'portfolio_trades',ledgers)
    write(out,'calendar',calendar)
    return results,indices,rejections


def status(m,sl,c,i,index,reject):
    if not sl.entry_signal[i]:
        return 'no_signal'
    if (c,i) in index:
        return 'bought'
    if (c,i) in reject:
        return 'rejected'
    if i==len(m.cal)-1:
        return 'end'
    require(any(k==c and j<i<t['end'] for (k,j),t in index.items()),'unexplained nonfill')
    return 'occupied'


def rows(m,items,idx,reject,out):
    signals,events = [],[]
    ranks=list(m.ranks['22'])
    for c,o in items.items():
        for i in np.flatnonzero(o.a.entry_signal|o.d.entry_signal|o.p1.entry_signal):
            a,d = idx['A'].get((c,i)),idx['D'].get((c,i))
            u,v = o.u.iloc[i],o.v.iloc[i]
            x = dict(code=c,signal=m.cal[i],rank22=ranks.index(c)+1,
                     dna22=m.dna[c][0][i,0],dna25=m.dna[c][1][i,0],phase22=u.stage,
                     phase25=v.stage,phase_p1=o.p1.stage[i],wave22=u.wave,wave25=v.wave,
                     funding20=u.funding20,raw_open=o.a.raw_open[i],raw_close=o.a.raw_close[i])
            for k in ('open','high','low','close','volume','atr','white','yellow','j','prev_j','dy','dw',
                      'r60','volume_ratio','key_up','key_down','above_s1','heavy_clear','near','flow','shrink5'):
                x[k]=v[k]
            for k in o.detail.columns:
                x['wave25_'+k]=v[k]
                x['p1_'+k]=o.detail.iloc[i][k]
            for k,sl in [('A',o.a),('D',o.d),('P1',o.p1)]:
                x[k+'_signal']=sl.entry_type[i]
                x[k+'_status']=status(m,sl,c,i,idx[k],reject[k])
            for key,sl,modern in [('A',o.a,True),('D',o.d,False)]:
                if sl.entry_signal[i]:
                    kind=sl.entry_type[i]
                    x[key+'_other_blocks']=failures(m,c,o,i,kind,modern)
                    x[key+'_other_anchor']=(v if modern else u).get('anchor_'+kind)
            signals.append(x)
            if not (a or d):
                continue
            group = ('shared' if a and d else 'new_only' if d else
                     'old_win' if a['ret']>=0 else 'old_loss')
            change=(d['pp'] if d else 0)-(a['pp'] if a else 0)
            rate_effect=(d['ret']-a['ret'])*a['before']*100/len(items) if a and d else None
            events.append(x|dict(group=group,entry=m.cal[i+1],delta_pp=change,
                                 rate_pp=rate_effect,base_pp=change-rate_effect if a and d else None)|
                          {k+'_'+f:val for k,ev in [('A',a),('D',d)] if ev for f,val in ev.items() if f!='actions'})
    write(out,'signals',signals)
    write(out,'attribution',events)
    frame=pd.DataFrame(events)
    return frame.groupby('group').delta_pp.agg(['size','sum']).to_dict('index')


def write(out,name,rows):
    pd.DataFrame(rows).to_csv(out/(name+'.csv'),index=False,encoding='utf-8-sig')
