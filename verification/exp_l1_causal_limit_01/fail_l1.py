"""Raw-free packaging of the pre-formal EXP-L1 matched-ST hold."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import gzip
import json
import os

from contracts_l1 import RUN,pinned

OUT=RUN/"output"
STEM="EXP_L1_CAUSAL_LIMIT_01_20261205"
SCOPE=RUN/"EXP_L1_SCOPE_FREEZE.md"
SCOPE_SHA="2463bfe648ce6a5c5df9c26aea114f8aa4a3927607607b18ccbed1ca3aafde3b"
ST_EVIDENCE={
    "ACT106_historical_audit":dict(sha256="19376e02159f44cb031c6bc3cbd770db56f41d79dd0106669845526bc41dbbfe",
        known_st=None,known_non_st=None,unclassified_obs=5132938,
        meaning="Historical audit has no classified risk-warning series"),
    "owner_latest_security_master":dict(owner="com.lexi.research.shared/security/a_share_security_master_latest.parquet",
        check_scope="PARQUET_FOOTER_ONLY_NO_DATA_ROWS_READ",rows=5541,columns=["trade_date","ts_code","name"],
        footer_trade_date_min=20260812,footer_trade_date_max=20260812,
        reason="The sole snapshot date follows cutoff 2025-12-31 and cannot be back-propagated"),
    "approved_ACT117_native_CAS_and_GBBQ":dict(contains_asof_ST_state=False,status="SNAPSHOT_ONLY_NOT_DAILY_PIT"),
}
BUCKETS=("R1_R2","R3","R4_R5")
POOLS=("TOP3","TOP5")
H=(2,3,5)
ARMS=("L1_LIMIT","L1_MARKET","ANTI_LIMIT")
FEES=(0,40,60,80)
METRICS=("intent_n","filled_n","near_filled_n","entry_fill_rate","annual_ITT","full_ITT","daily_decayed_ITT_756",
         "near_ITT","filled_net_mean","filled_ES05","matched5_D_excess","fullA_D_excess","p_raw","Holm_p",
         "versus_market","versus_anti","ES05_noninferiority","H_actual_hist","entered_unmatured",
         "entered_target_after_cutoff","entered_due_unsettled")


def encode(v):
    return json.dumps(v,sort_keys=True,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()+b"\n"


def digest(b):
    return sha256(b).hexdigest()


def scoped_receipt(path,pin):
    loc=path.resolve(strict=True)
    if not loc.is_relative_to(RUN.resolve()) or loc.parent not in (OUT,RUN/"logs",RUN/"inputs",RUN):
        raise ValueError("technical evidence must be an exact run-owned receipt")
    content=pinned(loc,pin)
    return json.loads(content),dict(path=str(loc.relative_to(RUN)),bytes=len(content),sha256=pin)


def machine(path,pin):
    scope=pinned(SCOPE,SCOPE_SHA)
    prelude=RUN/"logs/EXP_L1_PURE_PREFLIGHT.log"
    prelude_bytes=prelude.read_bytes()
    synthetic=json.loads(prelude_bytes)
    assert synthetic["kind"]=="SYNTHETIC_AND_PINNED_METADATA_ONLY" and synthetic["real_economic_bytes"]==0
    assert len(list(OUT.glob("*FORMAL_STARTED*")))==0 and len(list(RUN.glob("*FORMAL_RELEASE*")))==0
    receipt,ref=scoped_receipt(path,pin)
    assert receipt["status"]=="TECHNICAL_DATE_ONLY_PREFLIGHT_PASS" and receipt["date_word_bytes"]==36
    assert len(receipt["probe_rows"])==receipt["ordinary_body_open_denials"]==9
    assert receipt["V1_before"]==receipt["V1_after"] and len(receipt["V1_before"])==3
    assert receipt["market_numeric_ohlcv_bytes_read"]==receipt["GBBQ_bytes_read"]==receipt["G4_bytes_read"]==0
    assert receipt["qfq_adjustment_input_bytes_read"]==receipt["prohibited_2026_plus_ohlcv_bytes_read"]==0
    assert not receipt["formal_nonce_created"] and receipt["formal_project_id"] is None
    slots=[]
    for b in BUCKETS:
        for p in POOLS:
            for h in H:
                by_arm={a:{str(f):dict(status="NOT_RUN",**dict.fromkeys(METRICS)) for f in FEES} for a in ARMS}
                slots.append(dict(regime=b,pool=p,H=h,status="NOT_RUN",Holm_slot_retained=True,
                    match_status="BLOCKED_MISSING_ASOF_ST",arms=by_arm,gate_result="NOT_RUN"))
    return dict(task="EXP-L1-CAUSAL-LIMIT-01",formal_project_id=None,ACT118_DISPATCH="BLOCKED",
       overall_status="HOLD_DATA_MATCHED_ST",G0="FAIL_STOP",economic_verdict="NOT_RUN",formal_started=False,
       official_run_count=0,benchmark="MATCHED_A20_PRICE_VOL",HISTORICAL_ST_PIT_STATUS="SNAPSHOT_ONLY_NOT_DAILY_PIT",
       benchmark_hold=dict(required="Five same-date controls with exact exchange, board and known contemporaneous ST",
          substitute_permitted=False,known_state_not_available=True,source_checks=ST_EVIDENCE),
       scope=dict(bytes=len(scope),sha256=SCOPE_SHA,formal_window=[20150105,20251231],warm=20110104,
            liquidity_amount20_CNY=150_000_000,fees_roundtrip_bp=FEES,rank_horizons=H,half_life=756,
            bootstrap=dict(primary_block=20,sensitivity_blocks=[10,40],replicates=9999,Holm_slots=18),
            matched_ranking="T-only empirical percentile L1 of amount20, raw close, realized volatility20"),
       execution_contract=dict(real_orders=False,proxy="DAILY_OPEN_PROXY",slot_replacement=False,
           same_original_buy_gate_for_all_arms=True,new_exclusion_of_one_price_limit_down=False,
           limit_equal_primary="UNCERTAIN_AT_LIMIT_ITT_ZERO",limit_equal_optimistic="NOT_RUN",
           unknown_positions="RIGHT_CENSORED_RETURN_NOT_IMPUTED",cap_reference_multiplier="1.00",H_target="T+H"),
       controls=dict(RESEARCH_ONLY=True,PRODUCTION_ALLOWED=False,FIT=0,grid_search_iterations=0,
           formal_ohlcv_bytes_read=0,formal_GBBQ_numeric_bytes_read=0,G4_bytes_read=0,
           qfq_adjustment_input_bytes_read=0,post_cutoff_numeric_bytes_read=0,
           buy_gate_updated=False,orders_sent=False,research_panel_writes=0),
       technical_preflight=receipt,technical_receipt=ref,
       synthetic_reference=synthetic,synthetic_reference_log=dict(path=str(prelude.relative_to(RUN)),
         sha256=digest(prelude_bytes),bytes=len(prelude_bytes)),
       stopped_before="ECONOMIC_PAYLOAD_READ_OR_FORMAL_NONCE",
       diagnostics=dict(EDGE20_causal_hold="NOT_RUN",year_and_era_metrics="NOT_RUN",
          all_A_equal_weight="NOT_RUN",same_day_peer_inference="NOT_RUN",ES05="NOT_RUN",
          sample_floors="NOT_RUN",H_actual="NOT_RUN",left_pending="NOT_RUN"),
       slots=slots)


def markdown(z):
    e=z["benchmark_hold"]["source_checks"]
    base=e["ACT106_historical_audit"]
    latest=e["owner_latest_security_master"]
    t=z["technical_receipt"]
    header=["# 【战法分类新方向独立预研｜EXP-L1-CAUSAL-LIMIT-01】正式经济评估停机回执","",
      "**HOLD_DATA_MATCHED_ST，G0 FAIL_STOP。** 冻结的 R01 五同伴主基准要求 T 当日可得且已验证的 ST 状态。当前批准的数据源缺少可覆盖历史窗的状态，正式运行以前置条件失败停机，经济裁决 NOT_RUN。",
      "",
      "## 来源核验与阻断点","",
      f"- ACT106 历史审计的 known_st 与 known_non_st 均为空，未分类 {base['unclassified_obs']:,} 个标的日。"
      "ACT117 准入的原生 OHLCV 和 GBBQ 没有可用于精确匹配的当时 ST 序列。",
      f"- 唯一定位的 owner 最新证券主表为 {latest['rows']:,} 行。只查页脚，日期上下界均为 2026-08-12，"
      "晚于本实验封存截止日 2025-12-31。没有读取该表数据行，也没有把当前名称回填成历史状态。",
      "- 五同伴必须是同日、同交易所及板块、同已验证风险警示状态且未入选的证券。保留缺失原因，未启用宽松的替代主基准。",
      "",
      "## 只读工程证据","",
      f"- 当轮日期头权限及 V1 核验绑定本地回执 `{t['path']}`，SHA-256 `{t['sha256']}`。"
      "9 处准入 CAS 共读取 36 B 日期头，V1 三哈希前后一致。未创建正式 nonce，"
      "未读取正式 OHLCV、GBBQ 数值、G4DAY 或复权缓存。",
      "- 上游 EDGE 实现已按作者 MIT 源码固定版本。通过合成的 20 日滚动标量对照、五匹配同伴排序及限价开盘边界检查。"
      "这些检查只验证已实现的机械条件。[作者源码](https://github.com/eguidotti/bidask/tree/729a44e27ed1ee3531166edcfb3923b6ead7443c)","",
      "## 实验裁决","",
      "| 环境桶 | TOP3 H2/3/5 | TOP5 H2/3/5 |","|---|---|---|"]
    for b in BUCKETS:
        header.append(f"| {b} | NOT_RUN | NOT_RUN |")
    header.extend(["","全部 18 主槽保留。限价、市价及反向限价的 0/40/60/80bp 收益、样本量、成交率、ES05、Holm、未成熟和实际持有期均为 NOT_RUN。"
        "正式项目编号待主控确认，ACT-118 派发保持 BLOCKED。FIT、网格搜索、研究面板写入及订单均为零。",""])
    return "\n".join(header).encode()


def publish(z):
    a=encode(z)
    b=gzip.compress(a,compresslevel=8,mtime=0)
    page=markdown(z)
    q=json.loads(gzip.decompress(b))
    assert q["economic_verdict"]=="NOT_RUN" and q["formal_project_id"] is None and len(q["slots"])==18
    assert all(cell["status"]=="NOT_RUN" and cell["intent_n"] is None and cell["Holm_p"] is None
        for row in q["slots"] for arm in row["arms"].values() for cell in arm.values())
    for name,data in ((STEM+".json.gz",b),(STEM+".md",page)):
        assert 0<len(data)<=9_000_000
        with (OUT/name).open("xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        print(name,len(data),digest(data))


if __name__=="__main__":
    a=ArgumentParser()
    a.add_argument("--receipt",type=Path,required=True)
    a.add_argument("--sha256",required=True)
    args=a.parse_args()
    publish(machine(args.receipt,args.sha256))
