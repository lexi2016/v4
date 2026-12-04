"""Render ACT116 fatal source-gap evidence without reading any market inputs."""
from collections import Counter
from hashlib import sha256
from itertools import product
from pathlib import Path
import gzip
import json

USER=Path("/Users/lexi")
RUN=Path(__file__).resolve().parent.parents[2]
OUT=RUN/"output"
STEM="ACT116_V60_2026_BLIND_OOS_VALIDATION_20261204"
ARMS=("B2_EX_STAR_NO_CHASE","B2_VOL_RANK_NO_CHASE","B2_EX_STAR","B4")
ACT086=USER/"Desktop/学习/v4_app/artifacts/ACT086_FROZEN_CONTRACT_20261201"
V1={
 "contract":(ACT086/"ACT086_FROZEN_MECHANICAL_CONTRACT_V1.json",
             "901807c86a75f931c89783eaf1fa1bfbdefb6fa40d5873a908fbd12c7479b42c"),
 "recorder":(USER/".codex/worktrees/act086-frozen-contract-20261201/verification/act086_frozen_contract/run_act086_forward_paper_recorder.py",
             "b5a2fad5d7c21bd231afd9f93827b82076cefab2b827a5a5a84635c073cc663e"),
 "manifest":(ACT086/"ACT086_FORWARD_FREEZE.json","efa2c445a71202d9a21f5975446353ceafd1ca35c05d5363aa2f8ae77a24fdba"),
}
OWNER=USER/"Library/Application Support/com.lexi.v35.local/state"
GBBQ_RECEIPT=OWNER/"workspace/数据/runtime/cache/data_layer_daily_formula_increment_update_v1/official_gbbq/capture_receipts/c0e8bb1b25afd31ad3bc4ed98bdf739089a0d3ced9e4a7823a023e3928abf90a.json"
AUTHORITY=OWNER/"research_panel_daily/receipts/a_sync_authority"
G4_REF=AUTHORITY/"official_daily/20261027/input.json"
REBUILD=AUTHORITY/"rebuild_candidates/sz301139.day"
RELEASE=USER/"Library/Application Support/com.lexi.v4.local/candidates/act032r-802104c1e-20261204/v4-r2-20261201-workbench-perfect-pattern-scheduler-r1/app"


def encode(x):
    return (json.dumps(x,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n").encode()


def evidence(path,expected=None):
    assert path.resolve()==path
    raw=path.read_bytes()
    digest=sha256(raw).hexdigest()
    assert expected is None or expected==digest, str(path)
    return raw,dict(path=str(path),bytes=len(raw),sha256=digest)


def meta(path,expected=None):
    raw,ref=evidence(path,expected)
    return json.loads(raw),ref


def v1():
    return {k:evidence(p,h)[1]["sha256"] for k,(p,h) in V1.items()}


def no_formal_token():
    return not any(OUT.glob("*FORMAL_STARTED*")) and not any(OUT.glob("*FORMAL_RELEASE*"))


def stat_identity(path):
    s=path.stat()
    return [s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns]


def snapshot(x):
    return {k:x[k] for k in ("path","identity","full_first","full_last")}


def classify(rows,life):
    groups={k:[] for k in ("earlier_CAS_with_tail","mirror_only_tail","no_tail_in_candidate_paths")}
    for r in rows:
        a=r["latest"][0] if r["latest"] else None
        m=r["mirror"]
        group=("earlier_CAS_with_tail" if a and a["latest_span"] else
               "mirror_only_tail" if m and m["latest_span"] else "no_tail_in_candidate_paths")
        groups[group].append(dict(symbol=r["symbol"],board=r["board"],
             latest_cas_tail=a["latest_span"] if a else None,mirror_tail=m["latest_span"] if m else None,
             official_delisting_effective_date=life.get(r["symbol"],{}).get("delisting_effective_date")))
    assert [len(v) for v in groups.values()]==[5,4,28]
    return groups


def source_report():
    all_dates,a_ref=meta(OUT/"ACT116_NATIVE_DATES_CANDIDATE.json")
    missing,m_ref=meta(OUT/"ACT116_MISSING_DEC3_CAS_DATE_WITNESS.json")
    mirror,r_ref=meta(OUT/"ACT116_MISSING_CAS_LATEST_MIRROR_WITNESS.json")
    policy,p_ref=meta(RELEASE/"contracts/a_share_daily_source_policy.json",
                      "2c883e0373400fb302bdba4197d23abae4e79f0127e2c1087a8eeee0d983aef0")
    lifecycle,l_ref=meta(RELEASE/"ops/a_share_lifecycle_notes.json",
                         "7403a9954d9ae915dcb99cbba03a5dd19d6b85152396c5ff0634e286cdd9357b")
    assert all_dates["names"]==5256 and len(missing)==len(mirror)==37
    assert all_dates["physical_ohlcv_payload_bytes"]==all_dates["physical_gbbq_payload_bytes"]==0
    boards=Counter(r["board"] for r in all_dates["entries"])
    assert boards["BJ"]==239
    life={r["ts_code"]:r for r in lifecycle["verified_delistings"]+policy["verified_delisting_additions"]}
    code="301139.SZ"
    x=next(r for r in all_dates["entries"] if r["code"]==code)["old_probe"]
    y=next(r for r in mirror if r["symbol"]==code)
    a,b=y["latest"][0],y["mirror"]
    official=life[code]
    assert (official["last_trading_date"],official["delisting_effective_date"])==("20261027","20261028")
    assert (x["full_last"],a["full_last"],b["full_last"])==(20261019,20260907,20260828)
    gaps=dict(symbol=code,expected_last_trading_date=20261027,delisting_effective_date=20261028,
        ACT078_native=snapshot(x),earlier_CAS=snapshot(a),installed_mirror=snapshot(b),
        rebuild_candidate=dict(path=str(REBUILD),identity=stat_identity(REBUILD),full_first=20250717,full_last=20260824,
          verified_in="Coordinator independent two 4-byte date-word inspection"),
        lifecycle_fact=official,coverage_status="NO_AUTHENTICATED_NATIVE_DAY_FOR_EXPECTED_TRADE")
    gbbq,g_ref=meta(GBBQ_RECEIPT,"78d0d2046b27d8e642ecf72550f1c6269c6dbdbd316f24726a6f91a0bee2e117")
    raw_id=stat_identity(Path(gbbq["raw"]["path"]))
    assert gbbq["coverage_end_date"]==20261203 and raw_id==[16777229,92302299,6043807,1796212701856867029]
    g4,g4_ref=meta(G4_REF)
    assert g4["target_date"]==20261027 and g4["source_kind"]=="TDX_OFFICIAL_G4DAY"
    sessions=all_dates["old_clock"]+all_dates["new_tail_clock"]
    return dict(exact_failure=gaps,roster_count=sum(boards.values()),boards=boards,actual_numeric_roster_count=None,
       date_probe=dict(old_name=all_dates["original_gen"],coverage_snapshot=all_dates["filenames_by_stamp"],
         union_structural_OOS_date_count=sum(x>=20260105 for x in sessions), last_five_structural_date_keys=sessions[-5:],
         primary_successful_scan_date_word_bytes=all_dates["date_probe_bytes"],
         overlap_differing_name_count=all_dates["witness"]["overlap_date_drift_symbols"],
         counts_do_not_include_separate_gap_or_sample_date_word_probes=True),
       gbbq=dict(immutable_capture_receipt=g_ref,receipt=gbbq,raw_identity=raw_id,raw_bytes_read=0),
       official_G4DAY=dict(descriptor_ref=g4_ref,descriptor=g4,member_suffixes=[".cod",".md1"],
         central_directory_metadata_only=True,entry_payload_read=False,
         scope="Alternate official packet metadata only; dispatched per-symbol native .day contract"),
       missing_Dec3_snapshot_by_board=Counter(r["board"] for r in missing),
       status_for_missing_Dec3_snapshot=classify(mirror,life),refs=[a_ref,m_ref,r_ref,p_ref,l_ref])


def result():
    assert no_formal_token()
    before=v1()
    _,d=evidence(RUN/"DISPATCH.md","86fb3ffa52aea246d1b93d3f605c3ea607834bade67f420f988013b3efba82a1")
    _,s=evidence(RUN/"ACT116_SCOPE_FREEZE.md","9e50f089528898f9678e2e90a37262604c2013c09afc6856f5a2db843148fe32")
    source=source_report()
    slots={}
    for fee in (40,0):
        slots[str(fee)]=[dict(arm=a,pool=p,H=h,status="NOT_RUN",n=None,trade_net_mean=None,win_rate=None,
                             D_excess_mean=None,D_excess_unfiltered_C0=None,BH_q=None,BY_q=None,
                             execution_rate=None,unmatured_entered_rows=None)
                         for a,p,h in product(ARMS,("ALL","TOP3","TOP5"),(2,3,5))]
    brief=[dict(r,fee_bp=40) for r in slots["40"] if (r["pool"],r["H"]) in (("TOP3",3),("TOP5",5))]
    assert len(brief)==8 and all(len(rows)==36 for rows in slots.values())
    after=v1()
    assert before==after and no_formal_token()
    return dict(task="ACT-116",schema="V60_2026_BLIND_PREOPEN_SOURCE_FAILSTOP_V1",
       gates=dict(G0="SOURCE_COVERAGE_FAIL_STOP",G1="NOT_RUN",G2="NOT_RUN"),
       overall_verdict="OOS_FAIL_STOP",G1_performance_status="NOT_RUN",
       reason="AUTHENTICATED_NATIVE_DAY_COVERAGE_INCOMPLETE_BEFORE_FORMAL",
       blind_window=[20260105,20261203],formal_started=False,formal_run_count=0,economic_repeats=0,
       parameter_tuning_iterations=0,source=source,upstream=dict(dispatch=d,corrected_scope=s),
       physical=dict(numerical_2026_ohlcv_bytes_read=0,numerical_GBBQ_bytes_read=0,post_20261203_bytes_read=0,
                     qfq_adjustment_input_bytes_read=0,live_market_reads=0,synthetic_bars=0),
       V1=dict(before=before,after=after,matched=True),
       safety=dict(RESEARCH_ONLY=True,PRODUCTION_ALLOWED=False,orders_sent=False,buy_gate_updated=False,
                   S_FIT=0,B_FIT=0,panel_writes=0),
       unmatured_entered_rows=None,unmatured_status="NOT_RUN",same_day_buy_sell_count=None,
       same_day_buy_sell_status="NOT_RUN",slots_by_cost=slots,receipt_40bp_cells=brief,
       G2_gap_strata=None,G2_market_strata=None,G2_tail_candidates=None,
       HISTORICAL_ST_PIT_STATUS="SNAPSHOT_ONLY_NOT_DAILY_PIT",
       warmup_status="Corrected intended causal-state start 2018-01-02, board floors inherited; NOT_RUN",
       technical_attempts_status="Date-only write-path failure recovered before numeric admission; logs preserved")


def markdown(z):
    g=z["gates"]
    return f"""# 【战法分类 V6.0｜ACT-116】2026 盲测源覆盖停止回执

G0 **{g['G0']}**。运行裁决 **{z['overall_verdict']}**，G1 经济表现 **{g['G1']}**，G2 和尾端样本均 **NOT_RUN**。本轮未启动正式盲测，未生成候选、成交、收益或统计检验。

## 原生 .day 覆盖缺口

- 301139.SZ 的已审核生命周期口径记最后交易日 **2026-10-27**、摘牌生效日 2026-10-28。已核原签 ACT078 原生文件日期头到 **2026-10-19**，较早不可变 CAS 到 **2026-09-07**，本地镜像到 **2026-08-28**，独立重建候选到 **2026-08-24**。经核来源缺少该标的预期交易段的原生逐股 .day。
- 5,256 名册含北交 239 只。12 月 3 日 CAS 有 5,219 只。其余 37 只中，5 只在较早 CAS 有尾段，4 只仅在可变镜像有尾段，28 只在已查候选原件中没有 10 月 19 日后的日期。两来源共同覆盖段有 1,328 只日期键不一致。全市场联合日期键延伸到 12 月 3 日，逐股覆盖仍未达到准入门。
- 10 月 27 日已留存 TDX 官方 G4DAY 包的中央目录为 .cod/.md1 布局，任务书规定原生逐股 .day。只核对输入描述、包存在性及中央目录类型，市场成员数据未读取或转换。
- 官方 GBBQ 有 12 月 3 日不可变采集回执并绑定原件，原件未打开。主扫描读取 16,195,788 字节 .day 日期头，另有局部样本和缺口日期头证明。2026 OHLCV 数值、GBBQ 数值、截止后行情数值、禁用复权缓存与面板写入均为 0。
- V1 三项 SHA-256 前后一致，拟合、调参、下单和生产动作均为零。预冻结的 2018 年起因果热身未运行。最后五个交易日仅有日期键覆盖证据。

## 未执行结果

两个费率各 36 格，共 72 格保留为 NOT_RUN。40bp 下四路策略的 TOP3/H3、TOP5/H5 共八项，收益、胜率、超额、BH-q、开盘执行率、成交与未成熟笔数均缺值。面板接入条件未满足。
""".encode()


def main():
    z=result()
    a=gzip.compress(encode(z),compresslevel=8,mtime=0)
    b=markdown(z)
    assert len(a)<=9000000 and len(b)<=9000000 and json.loads(gzip.decompress(a))["gates"]==z["gates"]
    for suffix,body in ((".json.gz",a),(".md",b)):
        dest=OUT/(STEM+suffix)
        with dest.open("xb") as f:
            f.write(body)
        print(dest.name,len(body),sha256(body).hexdigest(),flush=True)

if __name__=="__main__":
    main()
