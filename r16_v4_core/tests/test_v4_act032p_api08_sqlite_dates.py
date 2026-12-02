import json

from fastapi.testclient import TestClient

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.storage.db import V4Store

ISO = "2026-12-02"
COMPACT = "20261202"
STAGE = "STAGE_0930_0935"
POOL = "a_share_main_pool"
SYMBOL = "600001.SH"


def test_legacy_stage_dates_collapse_before_limit_and_writes_use_one_key(tmp_path):
    store = V4Store(tmp_path / "state.sqlite")
    with store.connect() as conn:
        conn.executemany(
            """INSERT INTO stage_selections
            (trade_date, stage, market, symbol, display_name, rank, signal_date, execution_ref)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (ISO, STAGE, "A", SYMBOL, "规范记录", 4, "20261201", "canonical"),
                (COMPACT, STAGE, "A", SYMBOL, "旧记录", 1, "20261201", "legacy"),
                (ISO, STAGE, "A", "600002.SH", "", 2, "20261201", "second"),
                (COMPACT, STAGE, "A", "600003.SH", "仅旧记录", 3, "20261201", "third"),
                (COMPACT, STAGE, "HK", "00700.HK", "腾讯", 1, "20261201", "hk"),
                (COMPACT, "STAGE_0935_0940", "A", SYMBOL, "", 1, "20261201", "other-stage"),
                ("20261201", STAGE, "A", SYMBOL, "", 1, "", "other-day"),
            ],
        )
    for date in (ISO, COMPACT):
        top = store.get_stage_selections(date, stage=STAGE, market="a", limit=2)
        assert [row["execution_ref"] for row in top] == ["second", "third"]
        all_rows = store.get_stage_selections(date)
        assert len(all_rows) == 5 and all(row["execution_ref"] != "legacy" for row in all_rows)
        canonical = next(row for row in all_rows if row["execution_ref"] == "canonical")
        assert canonical["trade_date"] == ISO and canonical["signal_date"] == "20261201"

    assert store.upsert_stage_selections([
        {"trade_date": COMPACT, "stage": STAGE, "symbol": SYMBOL, "rank": 6, "execution_ref": "corrected"},
        {"trade_date": ISO, "stage": STAGE, "symbol": "600003.SH", "rank": 7, "execution_ref": "new-third"},
    ]) == 2
    rows = store.get_stage_selections(ISO, stage=STAGE, market="A")
    assert [(row["execution_ref"], row["display_name"]) for row in rows] == [
        ("second", ""), ("corrected", "规范记录"), ("new-third", "仅旧记录"),
    ]
    with store.connect() as conn:
        physical = conn.execute(
            "SELECT trade_date, execution_ref FROM stage_selections WHERE stage=? AND market='A' AND symbol=? ORDER BY trade_date",
            (STAGE, SYMBOL),
        ).fetchall()
    assert [(row["trade_date"], row["execution_ref"]) for row in physical] == [
        (ISO, "corrected"), ("20261201", "other-day"), (COMPACT, "legacy"),
    ]


def test_legacy_pool_dates_collapse_in_api_and_keep_archived_payload(tmp_path):
    app = create_app(V4Config.from_env(tmp_path))
    store = app.state.store
    with store.connect() as conn:
        conn.executemany(
            """INSERT INTO preselection_pools
            (trade_date, pool_name, market, symbol, display_name, payload_json) VALUES (?, ?, ?, ?, ?, ?)""",
            [
                (ISO, POOL, "A", SYMBOL, "规范记录", json.dumps({"note": "canonical"})),
                (COMPACT, POOL, "A", SYMBOL, "旧记录", json.dumps({"note": "legacy"})),
                (COMPACT, POOL, "A", "600002.SH", "仅旧记录", json.dumps({"note": "legacy-only"})),
                (COMPACT, "a_share_other_pool", "A", SYMBOL, "", "{}"),
                (COMPACT, "hk_connect_pool", "HK", "00700.HK", "腾讯", "{}"),
            ],
        )
    assert store.get_preselection_pools(ISO) == store.get_preselection_pools(COMPACT)
    rows = store.get_preselection_pools(ISO)
    assert [(row["pool_name"], row["symbol"]) for row in rows] == [
        (POOL, SYMBOL), (POOL, "600002.SH"), ("a_share_other_pool", SYMBOL), ("hk_connect_pool", "00700.HK"),
    ]
    with TestClient(app) as client:
        for date in (ISO, COMPACT):
            response = client.get("/api/v4/preselection-pools", params={"date": date, "limit": 1})
            assert response.status_code == 200
            body = response.json()
            assert body["row_count"] == 3
            main = next(pool for pool in body["pools"] if pool["pool_id"] == POOL)
            assert main["pool_size"] == 2
            assert main["rows"][0]["note"] == "canonical"
            assert body["rows"][0]["note"] == "canonical"

    assert store.upsert_preselection_pools([
        {"trade_date": COMPACT, "pool_name": POOL, "symbol": SYMBOL, "payload": {"note": "updated"}},
        {"trade_date": ISO, "pool_name": POOL, "symbol": "600002.SH", "payload": {"note": "new"}},
    ]) == 2
    rows = [row for row in store.get_preselection_pools(ISO) if row["pool_name"] == POOL]
    assert [(row["trade_date"], row["display_name"], row["payload"]["note"]) for row in rows] == [
        (ISO, "规范记录", "updated"), (ISO, "仅旧记录", "new"),
    ]
    with store.connect() as conn:
        historical = conn.execute(
            "SELECT display_name, payload_json FROM preselection_pools WHERE trade_date=? AND pool_name=? AND symbol=?",
            (COMPACT, POOL, SYMBOL),
        ).fetchone()
    assert historical["display_name"] == "旧记录" and json.loads(historical["payload_json"]) == {"note": "legacy"}


def test_latest_security_names_order_mixed_dates_and_preserve_fallback_priority(tmp_path):
    store = V4Store(tmp_path / "state.sqlite")
    ranked_only = "600002.SH"
    store.upsert_security_master([
        {"trade_date": "20261201", "symbol": SYMBOL, "display_name": "旧证券主表"},
        {"trade_date": ISO, "symbol": SYMBOL, "display_name": "新证券主表"},
    ])
    with store.connect() as conn:
        conn.executemany(
            """INSERT INTO top200_daily(trade_date, rank, symbol, name, close, pct_chg, amount, daily_gain_rank_eligibility)
            VALUES (?, ?, ?, ?, 10, 2, 100, 'eligible')""",
            [
                ("20261201", 1, ranked_only, "旧排行"),
                (ISO, 1, ranked_only, "新排行"),
                ("20261203", 1, SYMBOL, "排行不替代主表"),
            ],
        )

    assert store.resolve_security_name(None, SYMBOL) == "新证券主表"
    assert store.resolve_security_name(None, ranked_only) == "新排行"
    assert store.resolve_security_name("2026-12-01", SYMBOL) == "旧证券主表"
    assert store.resolve_security_name("2026-12-01", ranked_only) == "旧排行"
    assert store.resolve_security_name("2026-11-30", SYMBOL) is None
    assert store.resolve_security_name("2026-12-04", SYMBOL) is None

    store.upsert_security_master([
        {"trade_date": COMPACT, "symbol": SYMBOL, "display_name": "同日紧凑格式"},
    ])
    assert store.resolve_security_name(None, SYMBOL) == "新证券主表"



def test_explicit_stage_day_does_not_borrow_a_name_from_another_session(tmp_path):
    historical, selection_named = "20261130", "600004.SH"
    app = create_app(V4Config.from_env(tmp_path))
    store = app.state.store
    store.upsert_security_master([
        {"trade_date": ISO, "symbol": SYMBOL, "display_name": "未来证券名"},
        {"trade_date": ISO, "symbol": selection_named, "display_name": "未来主表名"},
        {"trade_date": "2026-02-30", "symbol": SYMBOL, "display_name": "无效日期主表名"},
    ])
    store.upsert_workbench_selections([
        {"trade_date": historical, "symbol": selection_named, "selection_group": "192", "display_name": "同日工作台名"},
    ])
    store.upsert_stage_selections([
        {"trade_date": historical, "stage": STAGE, "symbol": SYMBOL, "rank": 1},
        {"trade_date": historical, "stage": STAGE, "symbol": selection_named, "rank": 2},
    ])
    with TestClient(app) as client:
        result = client.get("/api/v4/workbench/stage", params={"date": historical, "stage": STAGE})
        assert result.status_code == 200
        assert [(row["symbol"], row["display_name"]) for row in result.json()["rows"]] == [
            (SYMBOL, None), (selection_named, "同日工作台名"),
        ]

    assert store.resolve_security_name("2026-02-30", SYMBOL) is None
    assert store.resolve_security_name("", SYMBOL) is None
