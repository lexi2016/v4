"""Read-only Sina snapshot and separate outcome ledger. Never imported by signals."""
from funnel import now,sha,dump,load,radar,HK
from datetime import datetime
import requests,json,re
import pandas as pd

URL='https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHKStockData'
def snapshot(w,slot,path,watch):
    params=dict(page=1,num=20,sort='changepercent',asc=0,node='sgt_hk')
    def get(settings):
        r=requests.get(URL,params=settings,headers={'Referer':'https://finance.sina.com.cn/'},timeout=(6,15),allow_redirects=False)
        r.raise_for_status()
        return r
    r=get(params)
    with (path/'raw.bin').open('xb') as f:f.write(r.content)
    dump(path/'source.json',dict(url=r.url,received=now().isoformat(),server=r.headers.get('Date'),sha=sha(r.content)))
    top=check(r.content,w,slot)
    if slot=='1615':return top
    tracked={r['symbol']:r for r in top if r['symbol'] in watch}
    if set(tracked)!=watch:
        # Keep only tracked codes and source digests from each temporary response.
        pins=[]
        for i in range(1,15):
            page=get(dict(params,page=i,num=60,sort='symbol',asc=1))
            pins.append(sha(page.content))
            rows=page.json()
            for row in rows or []:
                if row['symbol'] in watch and valid(row,w,slot):tracked[row['symbol']]=row
            if not rows or len(rows)<60 or set(tracked)==watch:break
        dump(path/'pages.json',pins)
    dump(path/'intraday.json',dict(watch=tracked,top20=top,slot=slot,missing=sorted(watch-set(tracked)),asof=now().isoformat()))
    return top
def valid(r,w,slot):
    tick=datetime.strptime(r['ticktime'],'%Y/%m/%d %H:%M:%S').replace(tzinfo=HK)
    return tick.date()==w.target and tick<=now() and (slot!='1615' or tick.hour>=16)
def check(raw,w,slot):
    rows=json.loads(raw)
    assert len(rows)==len({r['symbol'] for r in rows})==20
    assert all(re.fullmatch(r'\d{5}',r['symbol']) and valid(r,w,slot) for r in rows)
    assert all(float(a['changepercent'])>=float(b['changepercent']) for a,b in zip(rows,rows[1:]))
    return rows

def reason(r,card,news,facts):
    if r['code'] in card:return '命中'
    if not r['liquid']:return '流动性或股价门槛'
    if news:return '盘前公告线索未进入卡'
    if facts and facts['reasons']:return '公告或归母门禁'
    if r.get('build') or r.get('up5',0)>=4:return '建仓波漏抓或被拦截'
    if r.get('reversal'):return '反转K被拦截'
    if r.get('lower_wick') or r.get('spring'):return '反转K漏抓或被拦截'
    if r['signal']=='TREND':return '趋势通道未入选'
    return '无已证实启动信号，原因未定'

def report(w,top,screen,card,titles,facts,path,kind,original=None):
    pins={};closes=radar.snapshot(w.target,True,pins)
    tech={r['code']:r for r in screen['rows']}
    picks={r['code'] for r in card['watch']}
    results=[];seed=[]
    for i,t in enumerate(top,1):
        code='HK.'+t['symbol']
        if code not in tech:raise ValueError('universe mismatch '+code)
        r=tech[code]
        if code not in closes or abs(closes[code]['close']-float(t['lasttrade']))>.00001:
            raise ValueError('V4 close mismatch '+code)
        news=[dict(published=n['published_at'],title=n['title'],path=n['path']) for n in titles['rows']
              if t['symbol'] in n['members'] and re.search('補貼|批准|盈喜|訂單|納入|中標|盈利|購回|回購',n['title'])]
        f=facts['cards'].get(t['symbol'])
        label=reason(r,picks,news,f)
        record=dict(rank=i,code=code,name=t['name'],price=float(t['lasttrade']),pct=float(t['changepercent']),
            tick=t['ticktime'],amount=float(t['amount']),rank20=r['rank'],adv20=r['adv20'],signal=r['signal'],
            match=code in picks,actual_original=(code in original if original is not None else None),
            veto=r['reasons']+(f['reasons'] if f else []),cause=label,premarket_leads=news)
        results.append(record)
        if r['liquid']:seed.append(dict(code=code,cause=label,carry='RECHECK_ONLY'))
    summary=dict(date=str(w.target),status=kind,comparison='RESEARCH_ONLY',source='Sina sgt_hk',
        V4_close=pins,matched=sum(x['match'] for x in results),liquid=sum(tech[x['code']]['liquid'] for x in results),
        watch_count=len(picks),original_hits=sum(x['actual_original'] for x in results) if original is not None else None,
        rows=results)
    dump(path/'top20.json',summary)
    dump(path/'next_seed.json',dict(source_day=str(w.target),mode='RECHECK_ONLY_NO_BYPASS',rows=seed))
    lines=['# 港股通收盘错题 '+str(w.target),kind+'。新浪 sgt_hk 按涨幅降序，逐只对照 V4 收盘。公告标题仅为线索，不能推断上涨原因。','',
           f"研究卡 {len(picks)} 只，命中 {summary['matched']}/20，榜单中 {summary['liquid']} 只通过流动性层。"]
    if original is not None:lines.append(f"用户提供的原盘前六股命中 {summary['original_hits']}/20。修订卡为事后回放。")
    lines+=['','|排名|标的|涨幅|均额排名|判断|门槛及公告线索|','|---:|---|---:|---:|---|---|']
    for r in results:
        detail='、'.join(r['veto']+[x['published'][11:16]+' '+x['title'] for x in r['premarket_leads']]) or '—'
        lines.append(f"|{r['rank']}|{r['code']} {r['name']}|{r['pct']:.2f}%|{r['rank20']}|{r['cause']}|{detail}|")
    lines+=['','次日复查初池仅作研究提示，必须重新通过全部门槛。','、'.join(x['code'] for x in seed) or '空']
    with (path/'top20.md').open('x') as f:f.write('\n'.join(lines)+'\n')
    return summary
