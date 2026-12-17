from diagnose import *
from dot import classify,CATS
from fuyao import factors
from collections import Counter

def build(cfg,day,cache):
    proof={};days=calendar(cfg,proof)
    need(day in days and days.index(day)>0,'SESSION')
    dates=days[:days.index(day)];d1=dates[-1]
    board,prev=ranking(cfg,day,d1,proof);codes=set(board)
    model=pools(cfg,day,d1,proof);v,b,h,_,_,ht=model;union=v|b|h
    doc=dot_sources(cfg,day,d1,proof);scope,ann,even=doc
    fly=flywheel(cfg,proof)
    data=panel(cfg,d1,codes,proof)
    q,total,flt=history(cfg,ht,days,d1,codes|h,proof)
    u,news=factors(cfg,day,list(board),scope|union,cache,proof)
    out=[]
    def inspect(k):
        need(k in prev and k in q and q[k].iloc[-1].trade_date==d1,'D1_HISTORY_'+k)
        name=prev[k]['name'].upper()
        return wave(k,q[k],dates,'ST' in name or '退' in name,proof['ht_cutoff'])
    actual=rows(proof['ht']['path'])
    deltas=[abs(inspect(t['ts_code'])['HT_struct_score']-float(t['live_score'])) for t in actual]
    proof['HT_score_replay']=dict(n=len(deltas),max_abs_diff=max(deltas,default=0))
    need(max(deltas,default=0)<.00001,'HT_SCORE_PARITY')
    for i,(k,t) in enumerate(board.items(),1):
        signal=data.get(k,{})
        if signal.get('close') is not None:need(abs(signal['close']-prev[k]['close'])<.005,'CLOSE_'+k)
        row=diagnostic(k,t,prev[k],signal,total.get(k,{}),flt.get(k,{}),model,scope,inspect(k))
        d=classify(k,day,d1,union,doc,fly,news)
        out.append(dict(trade_date=day,rank=i,ts_code=k,name=t['name'],pct_chg=t['change_pct'],close=t['close'],open=t['open'],
                        signal_date=d1,**row,**d,**u[k],RESEARCH_ONLY=True))
    proof['pool_sizes']=dict(V4_PREMARKET=len(v),B1_60=len(b),HTFZ=len(h),union_hit=len(union),
                             dot_original=len(scope),dot_evening=even['pool_coverage']['union_count'])
    proof['union_minus_targets']=sorted(union-scope)
    proof['target_minus_union']=sorted(scope-union)
    proof['top200_five_buckets']=dict(as_of=iso(day),status='CLASSIFIED',
            counts={z:sum(t['five_bucket']==z for t in out) for z in BUCKETS})
    proof['hits']={z:sum(t[z] for t in out) for z in ['V4_PREMARKET','B1_60','HTFZ','union_hit','limit_up','limit_break','severe','dragon_tiger']}
    proof['dot_counts']={z:sum(t['dot_class']==z for t in out) for z in CATS}
    need(len(out)==len({a['ts_code'] for a in out})==sum(proof['dot_counts'].values())==sum(proof['top200_five_buckets']['counts'].values())==200,'FULL_RANK')
    return out,proof

def edge_table(out):
    picks=[]
    for a in out:
        if a['union_hit']:continue
        across=[(a['B1_gate_distance'],'B1-60',a['B1_reason']+f"，20日均额{a['avg_amount20_yi']:.5f}亿"),
                (a['V4_review_edge'],'R06B诊断',a['review_text']),(a['HT_edge'],'HTFZ',a['HT_gates']+f"，实体{a['body_pct']:.4f}%")]
        possible=[t for t in across if finite(t[0]) and 0<=t[0]<=.10]
        if possible:
            d,line,why=min(possible)
            picks.append((d,a['ts_code'],line,why,a))
    return sorted(picks,key=lambda t:t[:2])

def csv_bytes(out):
    f=io.StringIO()
    w=csv.DictWriter(f,fieldnames=list(out[0]));w.writeheader()
    for a in out:
        w.writerow({k:("'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v) for k,v in a.items()})
    return f.getvalue().encode('utf-8-sig')
def render(day,x,p):
    r=[];add=r.append;s=p['pool_sizes'];hits=p['hits']
    title=lambda a:a['name']+'（'+a['ts_code']+'）'
    add(f"# {iso(day)} 收盘涨幅前200 · 三线漏抓复盘")
    add(f"\n全市场符合条件 {p['rank']['count']:,} 只。三池去重 {s['union_hit']} 只，命中 {hits['union_hit']}/200，覆盖 {hits['union_hit']/200:.1%}。"
        f"未选中 {200-hits['union_hit']} 只。仅作研究，收盘涨幅不等于可实现收益。")
    add('\n|名单|原池|入榜|占榜单|池内入榜率|\n|---|---:|---:|---:|---:|')
    for z in ['V4_PREMARKET','B1_60','HTFZ','union_hit']:
        rate=f"{hits[z]/s[z]:.2%}" if s[z] else '—'
        add(f"|{z}|{s[z]}|{hits[z]}|{hits[z]/200:.2%}|{rate}|")
    add('\n入榜名单为 '+'、'.join(f"{title(a)} +{a['pct_chg']:.2f}%" for a in x if a['union_hit']) if hits['union_hit'] else '\n三池均未命中。')
    add('\n## 哪一步拦下了这些股票')
    add('\n|五桶|入榜数|三池外|\n|---|---:|---:|')
    for z,n in p['top200_five_buckets']['counts'].items():add(f"|{z}|{n}|{sum(a['five_bucket']==z and not a['union_hit'] for a in x)}|")
    add('\n按顺序归入首个符合项。历史不足25日或必要指标缺失、总市值估算超300亿、高开至少3%或此前连板、收盘或白线低于黄线，余下归核心漏网。五桶描述形态，是否漏选另看三池命中列。')
    def counts(items):return '，'.join(f'{k} {n} 只' for k,n in Counter(items).most_common())
    add('\n**V4 盘前池**　'+counts(a['V4_reason'] for a in x)+'。入场后还需 B2/B3 对应角色、风险分<45，并满足相应分≥70或综合分≥85。未发布拒选分数的股票只定位到角色层。')
    add('\n**B1-60**　'+counts(a['B1_reason'].split('分位')[0].split('，排名')[0].replace('EDGE20','EDGE20超限').replace('过EDGE','过EDGE但排名靠后') for a in x if not a['B1_60'])+'。依次核对签名公共池、20日均成交额区间 [0.5,1.5) 亿元、EDGE20 分位≤0.80 和冻结名次。')
    add('\n**航天**　'+counts(a['HT_reason'] for a in x)+'。向前5日找最近的阳线，涨幅≥4%、VR20≥1.5且收在上半区。回踩须低于波段最高收盘、收盘不破启动日低点。其余门禁与距离见 CSV。')
    add('\n## 边缘样本 Top 10')
    picks=edge_table(x)
    add(f"\n共 {len(picks)} 只候选。按相对门槛差≤10%从小到大，每股只列最近一项。B1 取首次可量化拦截，航天和 R06B 只计单项超限。过一关仍可能在下游落选。")
    add('\n|个股|复核口径|拦截项|距门槛|当日涨幅|\n|---|---|---|---:|---:|')
    for d,_,line,why,a in picks[:10]:add(f"|{title(a)}|{line}|{why}|{d:.2%}|{a['pct_chg']:.2f}%|")
    for label,col in [('航天','HT_edge'),('R06B','V4_review_edge')]:
        add('\n'+label+'单项边缘包括 '+('、'.join(f"{title(a)} {a[col]:.2%}" for a in x if finite(a[col]) and not a['union_hit']) or '无')+'。')
    add('\nR06B 复盘单列 J≤13、VR5/VR20 均≤0.85、总市值30–300亿、双线、S1及前20日防追高等条件。边缘代表值得复核，不能据此认定误杀或调整现役门槛。')
    add('\n## Dot 盘前可见性')
    dc=p['dot_counts'];fw=p['isolated_flywheel']
    add(f"\n三池并集 {s['union_hit']}，原目标 {s['dot_original']}，前晚风险表 {s['dot_evening']}。并集有 {len(p['union_minus_targets'])} 只未进入原目标，原件缺项 {', '.join(p['scope_gaps']) or '无'}。隔离飞轮核对 {fw['rows']:,} 条、{fw['stocks']} 股，冻结于 {fw['frozen']}。")
    add('\n'+'，'.join(f"{z} {dc[c]} 只" for z,c in zip(['A 未见盘前硬催化','B 仅见晚于08:30的相关信息','C 有证据的盘前漏检','D 范围外'],CATS))+'。D 优先按目标范围判定。例行通知、融资余额和仅有日期的公告不作硬催化。')
    for a in x:
        if a['dot_class']==CATS[3]:continue
        ev=a['evidence_time']+' '+a['evidence_title']
        if a['morning_seen']:ev+='　盘前已收 '+a['morning_display_at']+' '+a['morning_title']
        add(f"\n- {a['dot_class'][0]} · {title(a)}　{a['dot_reason']}。{ev.strip()}")
    if not dc[CATS[2]]:add('\n**C 类清单为空。** 现有材料未证明定向范围内有可抓而漏抓的硬催化。范围外个股未作全市场公告漏检判定。')
    add('\n## 同花顺金融数据 API')
    f=p['fuyao_counts']
    add(f"\n四批各50只，返回异动解读 {f['anomaly']} 只，未匹配 {200-f['anomaly']} 只。榜内涨停 {hits['limit_up']}，炸板 {hits['limit_break']}，龙虎榜 {hits['dragon_tiger']}。全市场涨停明细 {f['up']}，统计口径 {f['stat_up']}，统计封板率 {f['seal_rate']:.2%}，两接口分列。")
    add('\n🔴 在监名单　'+('、'.join(title(a)+' '+a['monitor_period'] for a in x if a['monitor_active']) or '未匹配'))
    add('\n涨停原因示例按榜单顺序列示。')
    for a in [t for t in x if t['limit_up']][:5]:add(f"- {title(a)}　{a['limit_up_reason']} · {a['limit_streak']}")
    for col,who in [('org_net_cny_1d','机构'),('hot_money_net_cny_1d','游资')]:
        have=sorted((a for a in x if finite(a[col])),key=lambda a:-abs(a[col]))
        add('\n'+who+'单日净额绝对值前3　'+('、'.join(f"{title(a)} {a[col]/1e4:+,.2f} 万元" for a in have[:3]) or '未披露'))
    add('\n## 数据边界')
    add(f"\nV4 官方 G4DAY 排名剔除停牌、首日新股和非股票。D−1 面板状态 {p['panel_status']}，已验 A 股增量块和双表指针，前复权指标取信号日。总股本锚点 {min((a['total_anchor'] for a in x if a['total_anchor']),default='未知')}，流通市值锚点 {min((a['float_anchor'] for a in x if a['float_anchor']),default='未知')}，按信号日收盘或涨幅推算，非当日精确股本。")
    add('\n同花顺异动解读为 AI 汇编，关联资讯不证明涨因。监控按采集时的 current 清单与生效区间交叉，单日和三日龙虎榜金额分列，空值表示未披露或未匹配。时间均为北京时间。未使用当前概念成分回测。')
    return ('\n'.join(r)+'\n').encode()
