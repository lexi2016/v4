"""Reconcile the atlas, select and render its sample, and package eight files."""
from argparse import ArgumentParser
from collections import Counter
from csv import DictReader
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic
from zipfile import ZIP_DEFLATED,ZipFile

import pandas as pd
import pyarrow.parquet as pq

from atlas_cli import locate,make_pdf,png
from atlas_stats import frame,sample,write_rows
from database import ARCHIVE,BIG,BRIDGE,DIAG,IS,LEFT,SCHEMA,digest
from rules import RULES,TAG_NAMES,TAG_TEXT
from run_atlas import CONTRACT,HERE,SAFETY,WITNESS,clock,custody,source_code

REPORT='W5_R03_FINAL_REPORT_20261208.md'
STATS='TOP200_ZGE_PATTERN_STATS_IS_DIAG.csv'
CONTRAST='TOP200_BIGMEAT_VS_ONEDAY_CONTRAST.csv'
PDF='TOP200_ZGE_CONTRAST_ATLAS.pdf'
SCHEMA_OUT='TOP200_DB_SCHEMA_AND_CLI_RECEIPT.json'
TESTS='UNIT_TESTS_AND_SMOKE_RECEIPT.json'
CHECK='CHECKSUMS_SHA256.json'
CLEAN='TEMP_CLEANUP_RECEIPT.json'
NAMES=(REPORT,STATS,CONTRAST,PDF,SCHEMA_OUT,TESTS,CHECK,CLEAN)
ZIP='V4_W5_R03_TOP200_KLINE_ATLAS_ZGE_20261208.zip'


def read_csv(path):
    with Path(path).open(newline='',encoding='utf-8-sig') as stream:
        return list(DictReader(stream))


def canvas_stats(root,phase):
    phase_path=root/phase
    receipt=custody.json_read(phase_path/'PHASE_RECEIPT.json')
    spec=root/'control'/CONTRACT
    if (receipt['status']!='PASS' or receipt['FIT'] or receipt['port_touches']
            or receipt['locked_spec_sha256']!=digest(spec)
            or any(digest(phase_path/name)!=hash for name,hash in receipt['stats_sha256'].items())):
        raise ValueError('PHASE_CUSTODY_FAILURE')
    rows=read_csv(phase_path/'event_coverage.csv')
    if (len(rows)!=receipt['coverage_sessions'] or any(int(r['top200'])!=200 for r in rows)
            or len(set(r['date'] for r in rows))!=len(rows)
            or sum(int(r['top200']) for r in rows)!=sum(receipt['rows'].values())):
        raise ValueError('TRADING_DAY_COVERAGE_FAILURE')
    for shard in receipt['shards']+receipt['bridge']:
        path=phase_path/shard['path']
        parquet=pq.ParquetFile(path)
        if (parquet.metadata.num_rows!=shard['rows'] or parquet.schema_arrow.metadata!=SCHEMA.metadata
                or not parquet.schema_arrow.equals(SCHEMA) or path.stat().st_size!=shard['bytes']
                or digest(path)!=shard['sha256']):
            raise ValueError(f'PARQUET_ACCEPTANCE_FAILED {path.name}')
    return receipt, rows


def generate(root,pdf_python):
    stage=root/'atlas'
    stage.mkdir()
    start=monotonic()
    scoped=[]
    for phase,scope in (('is',ARCHIVE),('is',IS),('diag',DIAG)):
        f=frame(root/phase/scope)
        f['atlas_scope']=scope
        scoped.append(f)
    coverage={}
    for f in scoped:
        scope=f.at[0,'atlas_scope']
        coverage[scope]=dict(events=len(f),days=int(f['event_date'].nunique()),
                             complete_41_observed=int(f.window_bars_observed.eq(41).sum()),
                             observed_bar_slots=int(f.window_bars_observed.sum()),
                             structural_slots=41*len(f),
                             t1_buyable=int(f.t1_buyable.sum()),
                             path_labels=dict(Counter(f.path_label)))
    combined=pd.concat(scoped,ignore_index=True)
    picked=sample(combined)
    del combined,scoped
    renders=[locate(root,date.fromisoformat(row['date']),row['code'],use_bridge=False) for row in picked]
    for required,result in zip(picked,renders,strict=True):
        if (result['rank']!=required['rank'] or result['path_label']!=required['label']
                or not result['t1_buyable'] or result['window_bars_observed']!=41):
            raise ValueError('ATLAS_SAMPLE_FRAME_DRIFT')
    out=stage/PDF
    make_pdf(renders,out,pdf_python)
    rpt=subprocess.check_output([pdf_python,'-B','-c',
             'import sys; from pypdf import PdfReader; p=PdfReader(sys.argv[1]); print(len(p.pages)); print(int(all((x.extract_text() or "").strip() for x in p.pages)))',str(out)],text=True).splitlines()
    if rpt!=['36','1']:
        raise ValueError('PDF_PAGE_OR_TEXT_ACCEPTANCE_FAILED')
    for i,row in enumerate(picked,1):
        row['page']=i
    tests=[]
    canaries=[('ARCHIVE_CANARY',date(2006,1,4),'600405.SH',False),
              ('SEALED_IS_CANARY',date(2008,1,2),'600372.SH',False),
              ('IS_DISPLAY_BRIDGE',date(2021,12,31),None,True),
              ('DIAG_CANARY',date.fromisoformat(next(item['date'] for item in picked if item['split']==DIAG)),
               next(item['code'] for item in picked if item['split']==DIAG),False),
              ('LATEST_NULL_RIGHT',date(2026,12,4),None,False)]
    for name,day,code,bridge in canaries:
        begin=monotonic()
        row=locate(root,day,code,use_bridge=bridge)
        target=stage/f'{name}.png'
        png(row,target,pdf_python)
        tests.append(dict(name=name,date=str(day),code=row['code'],rank=row['rank'],output=str(target),
                          sha256=digest(target),seconds=monotonic()-begin,observed_bars=row['window_bars_observed'],
                          mode=row['partition_scope']))
    if 'diagnostic display' not in tests[2]['mode']:
        raise ValueError('BRIDGE_PNG_VALIDATION_FAILED')
    sample_counts={label:int(sum(r['label']==label for r in picked)) for label in (BIG,LEFT)}
    stress_counts={label:{str(year):sum(r['date'].startswith(str(year)) and r['label']==label for r in picked)
                          for year in (2024,2026)} for label in (BIG,LEFT)}
    if sample_counts!={BIG:18,LEFT:18} or any(n<2 for ys in stress_counts.values() for n in ys.values()):
        raise ValueError('ATLAS_STRATIFICATION_FAILURE')
    custody.write(stage/'RENDER_RECEIPT.json',dict(status='PASS',proof='page count, text extraction, lookups, 41-bar sample windows',
                  **SAFETY,PDF_sha256=digest(out),PDF_bytes=out.stat().st_size,PDF_pages=36,seed=20261208,
                  scope_coverage=coverage,sample_counts=sample_counts,stress_strata=stress_counts,selection=picked,
                  PNG_canaries=tests,elapsed_seconds=monotonic()-start))
    print(json.dumps(dict(status='PASS',pages=36,pdf_bytes=out.stat().st_size,coverage=coverage,
                          tests=[round(r['seconds'],3) for r in tests]),ensure_ascii=False,allow_nan=False))


def pct(value):
    return f'{float(value):+.2%}' if value not in (None,'') else '未观测'


def report(receipts,witness,render,stats,contrast,revision):
    scope_display={ARCHIVE:'2006–2007 归档',IS:'2008–2021 IS',DIAG:'2022–2026 已揭示诊断'}
    coverage_lines=[]
    counts=render['scope_coverage']
    for scope in (ARCHIVE,IS,DIAG):
        c=counts[scope]
        coverage_lines.append(f"| {scope_display[scope]} | {c['days']:,} | {c['events']:,} | "
                              f"{c['complete_41_observed']:,} | {c['t1_buyable']:,} |")
    summary=['| 分片 | H5 均收益 | H10 均收益 | H10 胜率 | H10 P5 | 真大肉数 | 左尾数 |',
             '|---|---:|---:|---:|---:|---:|---:|']
    for row in stats:
        if row['pool']=='ALL_SIGNED_QUOTES' and row['pattern']=='ALL':
            summary.append(f"| {scope_display[row['scope']]} | {pct(row['h5_mean'])} | {pct(row['h10_mean'])} | "
                           f"{pct(row['h10_win_rate'])} | {pct(row['h10_p5'])} | "
                           f"{int(row['true_big_meat_count']):,} | {int(row['one_day_left_tail_count']):,} |")
    keys=('DUAL_BULL_mean_share_of_observed_days','ACCUMULATION_WAVE_presence_rate','B1_presence_rate',
          'B2_presence_rate','B3_presence_rate','FAKE_BREAK_presence_rate','S1_presence_rate','pre_amount20_pct','pre_pos750')
    titles=('双线多头天数占比','建仓波出现率','B1 出现率','B2 出现率','B3 出现率','假破出现率','高位 S1 出现率','事件前最新成交额分位','事件前最新 750 日价格分位')
    key_titles=dict(zip(keys,titles,strict=True))
    detail=['| 分片 | T−20 至 T−1 指标 | 真大肉 | 一日游左尾 | 差值 pp |',
            '|---|---|---:|---:|---:|']
    for row in contrast:
        if row['metric'] in key_titles and row['big_minus_tail'] not in (None,''):
            diff=float(row['big_minus_tail'])*100
            detail.append(f"| {scope_display[row['scope']]} | {key_titles[row['metric']]} | "
                          f"{pct(row['true_big_meat_value'])} | {pct(row['one_day_left_tail_value'])} | {diff:+.2f} |")
    total=sum(c['events'] for c in counts.values())
    bytes=sum(x['measured_output_total_bytes'] for x in receipts)
    art=sum(len(r['shards']) for r in receipts)
    return f"""# V4-W5-R03-TOP200-KLINE-ATLAS-ZGE · 2026-12-08

OWNER_AUTHORIZED_PROXY_RESEARCH / pit_certified=false / FIT=0 / REVEALED_DIAGNOSTIC。签名沪深代理底盘 SH_SZ_FULL_A_SIGNED_20Y，沿用静态 2025–2026 名称/ST 与缺省 2024 回退，北交所剔除。RESEARCH_ONLY=true，orders_sent=false，production_allowed=false，buy_gate_updated=false。8873、18874 访问 0。W5-R01 合同原字节通过复核。

## 全量底库

共有 **{total:,} 条事件**与 **{total*41:,} 个对齐日线槽**。全量覆盖签名交易日 {receipts[0]['first']} 至 {receipts[1]['last']}，每天 200 条。按全沪深签名有效报价中当日有效前复权收盘对上一可观察收盘的涨幅排序，同涨幅按证券代码升序，保留当日共同池标记。成交额及成交量为原生口径，保存比例前复权和原始 OHLC。

| 物理分片 | 交易日 | Top200 事件 | 41 根均可观察 | T+1 严格开盘代理可买 |
|---|---:|---:|---:|---:|
{chr(10).join(coverage_lines)}

{art} 个事件月份 Parquet 加独立诊断展示桥，本地合计 {bytes:,} B。每行固定 T−20 至 T+20 的 41 个交易日槽。签名行情停牌/缺失及首尾不可见日期保留 null。2021 年最后 20 日另有 4,000 条已揭示展示路径补件，IS 的主分片、未来收益标签和统计不读取这批后缀。2026 年末超出签名截止日的交易日同样明确为空。签名数据无逐日 PIT 流通股本，换手率字段空值，成交量比、量倍和成交额可核。成交额分位为全签名有效截面的 AMT20 秩，三年分位至少需要 750 根有效历史日线。

## 事后路径与形态解剖

H5/H10 从 T+1 开盘进入，固定于 T+6/T+11 开盘退出，买卖各计 30bp；开盘涨停、停牌、比较基准不明等状态保留，退出受阻或未成熟的对应收益为空。浮盈/浮亏是相对于含成本入价的净浮动收益极值，包含持有日高低及预定退出开盘价；路径标签要求 H10 和持有窗口均可观察。真大肉要求 H10 ≥ +10% 且最大浮亏 > −8%，一日游左尾要求 H10 ≤ −10% 或最大浮亏 ≤ −15%。

{chr(10).join(summary)}

形态出现与计数严格使用 T−20 至 T−1；统计表分别给全部报价、池内、池外，披露条件可判断数、可买数和 H5/H10 有效样本数。比较表按两个事后标签描述同期差异，留存可观察分母。预注册命中/未观测状态、所有门槛和标签位在架构回执中。已揭示数据保留诊断身份，不构成预测检验。

{chr(10).join(detail)}

## 图册与复现

PDF 按 20261208 随机种子和年份/大盘状态分层选择可买且具备完整 41 根的样本，真大肉 18 页、左尾 18 页。两个标签在 2024、2026 各有 2 页。矢量 PDF 36 页，包含红涨绿跌、白黄双线、T=0 轴、关键 K／买点／预警栏、量倍／地量以及 KDJ J=13。

只读 CLI 支持 `--date`、`--code`、`--label` 的联合或单独检索。指定完整日期与代码直达对应月份。默认允许 2021 年末展示桥，`--pure-is` 保持物理 IS 视图。CLI 入口和命令见架构回执和仓内 README。5 次跨期 PNG 验证耗时 {', '.join(f"{x['seconds']:.2f}s" for x in render['PNG_canaries'])}；本地 Parquet 完整保留。

## 验签证据

IS 隔离探针拒绝 {len(witness['known_post_cutoff_probes'])} 条 2022+ 已知路径，行、页脚和总读入均 0 B。原始隔离流程首次生成后，统计的 Arrow 列投影参数与库版本不兼容，续接时发现 Parquet 列表子字段名称由库归一化。恢复执行对 192 个已落盘分片逐值比对并复用原字节；先完成 IS 回执，再开启已揭示阶段。源码提交 `{revision}`。生产部署、下单和模型拟合均为 0。

## RSI

- R · 已构建全量 Top200 事件底库、固定窗口、形态对照及 36 页图册。
- S · 停牌、上市历史、窗口边缘和缺少 PIT 股本分别呈现空值，压力段仅用于已揭示描述。
- I · 后续复盘可通过任意事件的同一渲染入口按需取图，物理区分已揭示展示后缀。
"""


def package(root):
    spec=custody.json_read(root/'control'/CONTRACT)
    if spec['source_sha256']!=source_code():
        raise ValueError('REPORT_SOURCE_DIFFERS_FROM_FROZEN_COMPUTATION')
    phase=[canvas_stats(root,name)[0] for name in ('is','diag')]
    if phase[0]['last']!='2021-12-31' or phase[1]['first']!='2022-01-04' or phase[1]['last']!='2026-12-04':
        raise ValueError('FINAL_BOUNDARY_FAILURE')
    witness=custody.pin(root/'is'/WITNESS,phase[0]['isolation_witness_sha256'])
    run_bind=custody.json_read(root/'diag/CLAIM.json')
    if (witness['IS_2022_plus_read_bytes']!=0 or run_bind['isolation_receipt_sha256']!=digest(root/'is/PHASE_RECEIPT.json')
            or run_bind['spec_sha256']!=digest(root/'control'/CONTRACT)
            or sum(r['rows'] for r in phase[1]['bridge'])!=4000):
        raise ValueError('IS_PHYSICAL_OR_DIAGNOSTIC_BRIDGE_FAILURE')
    smoke=custody.json_read(root/'smoke/SMOKE_RECEIPT.json')
    render=custody.json_read(root/'atlas/RENDER_RECEIPT.json')
    visual=custody.json_read(root/'atlas/VISUAL_REVIEW_RECEIPT.json')
    if (smoke['status']!='PASS' or render['status']!='PASS' or visual['status']!='PASS'
            or render['PDF_sha256']!=digest(root/'atlas'/PDF) or visual['PDF_sha256']!=render['PDF_sha256']):
        raise ValueError('ATLAS_RENDER_VISUAL_BINDING_FAILURE')
    out=root/'release'
    out.mkdir()
    stats=[row for name in ('is','diag') for row in read_csv(root/name/'pattern_stats.csv')]
    contrasts=[row for name in ('is','diag') for row in read_csv(root/name/'contrast.csv')]
    if len(stats)!=96 or len(contrasts)!=74:
        raise ValueError(f'REPORT_TABLE_CARDINALITY {len(stats)} / {len(contrasts)}')
    write_rows(out/STATS,stats)
    write_rows(out/CONTRAST,contrasts)
    (out/PDF).write_bytes((root/'atlas'/PDF).read_bytes())
    revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    (out/REPORT).write_text(report(phase,witness,render,stats,contrasts,revision),encoding='utf-8')
    run_metadata=dict(**SAFETY,rank_count=200,event_window_offsets=list(range(-20,21)),
                      tag_bit_names=TAG_NAMES,tag_text=TAG_TEXT,rules=RULES,
                      phase_format='monthly Parquet fixed-size list 41 with nullable typed struct',
                      schema=[dict(field=f.name,type=str(f.type)) for f in SCHEMA],read_only_event_db=str(root),
                      cli=f'"$PANEL_PYTHON" -B {HERE}/atlas_cli.py --dataset "{root}" --date 2008-01-02 --code 600372.SH --pure-is',
                      cli_named_inputs=['--date','--code','--label','--pure-is','--output','ATLAS_PDF_PYTHON'],
                      graphics_requirements='Python with reportlab and pypdfium2 + embedded STHeiti Light (or ATLAS_CJK_FONT)',
                      uri_scope='ordinary local atlas paths, unmodified V4 signed market inputs',contract_sha256=digest(root/'control'/CONTRACT),
                      sources_sha256={p.name:digest(p) for p in sorted(HERE.glob('*.py'))},phase=phase,
                      atlas_sample_diagnostics=render,phase_receipt_sha256={p:digest(root/p/'PHASE_RECEIPT.json') for p in ('is','diag')})
    custody.write(out/SCHEMA_OUT,run_metadata)
    custody.write(out/TESTS,dict(**SAFETY,status='PASS',smoke=smoke,IS_isolation=witness,visual_review=visual,
                  parquet_validated=sum(len(p['shards'])+len(p['bridge']) for p in phase),
                  table_counts=dict(pattern_rows=len(stats),contrast_rows=len(contrasts)),day_rank_cardinality=200,
                  W5_R01_contract_still_signed=spec['W5_R01_contract_sha256'],source_revision=revision,
                  pdf_sha256=render['PDF_sha256'],png_canaries=render['PNG_canaries']))
    custody.write(out/CLEAN,dict(**SAFETY,status='PASS',scope='R03 only',owner='CODEX_MAC',at=clock(),
                  retained=['signed input references','monthly event Parquet','failed phase receipts and output logs',
                            '36-page atlas','bounded validation PNGs','release ZIP','local independent review artifacts'],
                  no_raw_market_data_copy=True,bulk_per_event_png_files=0,
                  task_owned_intermediate_json_and_PDF='Removed automatically with TemporaryDirectory',manual_deleted_paths=[],
                  ttl='Observe owned regenerable previews for three days; preserve signed phase evidence and final atlas.'))
    inventory={name:dict(bytes=(out/name).stat().st_size,sha256=digest(out/name)) for name in NAMES if name!=CHECK}
    custody.write(out/CHECK,dict(algorithm='SHA-256',scope='All ZIP members except this manifest',members=inventory))
    inventory[CHECK]=dict(bytes=(out/CHECK).stat().st_size,sha256=digest(out/CHECK))
    artifact=root/ZIP
    with ZipFile(artifact,'x',compression=ZIP_DEFLATED,compresslevel=7) as z:
        for name in NAMES:
            z.write(out/name,arcname=name)
    with ZipFile(artifact) as z:
        if (tuple(z.namelist())!=NAMES or z.testzip() is not None
                or any(len(payload:=z.read(name))!=item['bytes'] or sha256(payload).hexdigest()!=item['sha256']
                       for name,item in inventory.items())):
            raise ValueError('ZIP_BYTES_OR_NAMES_MISMATCH')
    size=artifact.stat().st_size
    if not 0<size<=8_500_000:
        raise ValueError(f'ZIP_SIZE_FAILURE {size}')
    r01_contract=Path(custody.json_read(root/'SOURCE_BINDINGS.json')['r01'])
    if digest(r01_contract)!=spec['W5_R01_contract_sha256']:
        raise ValueError('SHADOW_CONTRACT_AFTER_STATE_DRIFT')
    custody.write(root/'LOCAL_ZIP_VERIFICATION.json',dict(**SAFETY,status='PASS',bytes=size,sha256=digest(artifact),
                  names=list(NAMES),member_sha256='PASS',archive_crc='PASS',source_revision=revision,
                  events=sum(sum(x['rows'].values()) for x in phase),days=sum(x['coverage_sessions'] for x in phase),
                  pdf_pages=36))
    print(f'LOCAL_ZIP_PASS {size} {digest(artifact)}')


def main():
    ap=ArgumentParser()
    ap.add_argument('--root',type=Path,required=True)
    ap.add_argument('--pdf-python',default=os.environ.get('ATLAS_PDF_PYTHON',sys.executable))
    ap.add_argument('mode',choices=('render','package'))
    a=ap.parse_args()
    if a.mode=='render':
        generate(a.root,a.pdf_python)
    else:
        package(a.root)


if __name__=='__main__':
    main()
