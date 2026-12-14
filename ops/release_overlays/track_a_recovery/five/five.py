"""Export independently sourced A-share shadow pools. No server, broker or schedule."""
from collections import Counter
from html import escape
from datetime import datetime
import json, csv, hashlib, io, re

IDS = ('B1-60', 'OLD28_R1', '真193', '航天发展A', '航天发展B')
FLAGS = dict(RESEARCH_ONLY=True, production_allowed=False, orders_sent=False,
             buy_gate_updated=False, FIT=0, pit_certified=False, NO_GO=True)


def require(test, why):
    if not test:
        raise ValueError(why)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def validate(batch):
    require(batch['market'] == 'A' and batch['mode'] == 'SHADOW', 'market/mode')
    d, t = batch['signal_date'], batch['target_date']
    for date in (d, t):
        require(re.fullmatch('[0-9]{8}', date) and datetime.strptime(date, '%Y%m%d'), 'date')
    require(d < t and re.fullmatch('[a-f0-9]{64}', batch['generation']), 'binding')
    require(tuple(x['pool_id'] for x in batch['pools']) == IDS, 'order')
    for p in batch['pools']:
        require(re.fullmatch('[a-f0-9]{64}', p['source_sha256']), 'source')
        require(p['status'] in ('SELECTED', 'BLOCKED_NON_R1', 'NO_SIGNAL', 'REGIME_BLOCKED', 'NOT_RUN'), 'unknown')
        require(bool(p['rows']) == (p['status'] == 'SELECTED'), 'wrong empty status')
        seen = set()
        for i, row in enumerate(p['rows'], 1):
            code = row['ts_code']
            require(re.fullmatch(r'(?:6[0-9]{5}\.SH|[03][0-9]{5}\.SZ)', code), 'market')
            require(code not in seen and row['rank'] == i, 'duplicate/rank')
            require((row['signal_date'], row['target_date']) == (d, t), 'stale')
            require(row['name'] and row['name'][0] not in '=+-@\t\r\n', 'name')
            seen.add(code)


def encode(rows):
    return ''.join(row['ts_code'][:6] + '\r\n' for row in rows).encode('ascii')


def groups(pools):
    unique, count = {}, Counter()
    for p in pools:
        for row in p['rows']:
            code = row['ts_code']
            require(unique.setdefault(code, row)['name'] == row['name'], 'identity')
            count[code] += 1
    return [r for c, r in unique.items() if count[c] >= 2], list(unique.values())


def export(batch, out):
    validate(batch)
    d, t = batch['signal_date'], batch['target_date']
    pools = batch['pools']
    joint, union = groups(pools)
    target = out / 'preselection_pools' / t
    receipts = target / 'receipts'
    txt = out / '富途导入'
    receipts.mkdir(parents=True)
    txt.mkdir()
    def put(path, obj):
        raw = json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False).encode() + b'\n'
        with path.open('xb') as stream:
            stream.write(raw)
        return digest(raw)
    info = {k:v for k,v in batch.items() if k != 'pools'}
    meta = {**info, **FLAGS, 'registry': []}
    pending = [p['pool_id'] for p in pools if p['status'] == 'NOT_RUN']
    scope = f'已核 {len(pools)-len(pending)}/5 池' if pending else '全部五池'
    summary = f'{d} 收盘 → {t} 观察 ｜ {scope}，去重 {len(union)} 只 ｜ 两池及以上 {len(joint)} 只'
    warning = batch['notice']
    doc = ['<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">',
           '<title>五池研究预选</title><style>body{font:16px/1.6 system-ui;color:#163248;margin:auto;max-width:1040px;padding:20px}aside{background:#fff0cd;padding:12px}table{width:100%;text-align:left;border-collapse:collapse}td,th{border-bottom:1px solid #ddd;padding:5px}h2{font-size:19px}h1{font-size:24px}section{overflow:auto}a{color:#066457}</style>',
           '<h1>五个独立预选池 · 仅供研究</h1>', escape(summary), '<aside>'+escape(warning)+'</aside>']
    buf = io.StringIO()
    writer = csv.writer(buf)
    fields = ['池内序号','股票代码','名称','收盘','白线','黄线','原池依据','风险提示']
    writer.writerow(['信号日','观察日','预选池',*fields])
    for i, pool in enumerate(pools, 1):
        key = pool['pool_id']
        rows = pool['rows']
        sha = put(target / (key+'.json'), {**info, **pool, **FLAGS, 'trade_date':t, 'source_role':key})
        receipt = dict(pool_id=key, count=None if pool['status'] == 'NOT_RUN' else len(rows), status=pool['status'], sha256=sha,
                       source_sha256=pool['source_sha256'], mode='SHADOW', signal_date=d,
                       target_date=t, market='A', generation=batch['generation'], **FLAGS)
        put(receipts / (key+'.json'), receipt)
        meta['registry'].append(receipt)
        label = '未完成，数量未知' if pool['status'] == 'NOT_RUN' else f'{len(rows)} 只'
        doc.append(f'<h2>{i} · {key}　{label}</h2><p>{escape(pool["reason"])}</p>')
        if not rows:
            continue
        doc.append('<section><table><tr>'+''.join('<th>'+x+'</th>' for x in fields)+'</tr>')
        for row in rows:
            a = [row[x] for x in ('rank','ts_code','name','close','W','Y','basis','warning')]
            writer.writerow([d,t,key,*a])
            doc.append('<tr>'+''.join('<td>'+escape(str(x))+'</td>' for x in a)+'</tr>')
        doc.append('</table></section>')
    files = [(x['pool_id'], x['rows']) for x in pools]
    files.extend([('多模型共同命中', joint), ('已核四池去重汇总' if len(pending)==1 else ('部分去重汇总' if pending else '全部去重汇总'), union)])
    for i, (label, rows) in enumerate(files, 1):
        if rows:
            with (txt / f'{i:02d}_{label}_{t}.txt').open('xb') as stream:
                stream.write(encode(rows))
    put(target/'registry.json', {**meta, 'pending':pending, 'coverage':scope, 'joint_known':len(joint), 'union_known':len(union), 'joint':None if pending else len(joint), 'union':None if pending else len(union)})
    (out/'五池明细.csv').write_bytes(buf.getvalue().encode('utf-8-sig'))
    (out/'五池预选.html').write_text('\n'.join(doc), encoding='utf-8')
