import csv
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

from stage_center.live_collectors import collect_a_share_auction
from v4_core.runner.native_capture import futu_stage_role
from v4_core.runner.stage_a_shared_handoff import owner_pin


def test_stage_0925_governed_transaction_original_uses_the_exact_dated_collector(tmp_path):
    fixture = Path(__file__).parents[1] / "stage_0925_20260730_tdxpy_provider_snapshot.json"
    original = fixture.read_bytes()
    assert sha256(original).hexdigest() == "91f0eedfaf07e662b985b15e9ee3b9cdb5fea34bc793a31529611f5ced2e3793"
    payload = json.loads(original)
    day = payload["trade_date"]
    transactions = [item for item in payload["rows"] if item.get("source_method") == "pytdx.hq.get_history_transaction_data"]
    assert len(transactions) == 146

    # Feed the existing collector format in isolation. The fixture attests history, not a new natural attempt.
    day_iso = datetime.strptime(day, "%Y%m%d").date().isoformat()
    path = tmp_path / "generated_stages" / day / f"generated_stage1_0925_auction_{day}.csv"
    path.parent.mkdir(parents=True)
    fields = ("stock_code", "last_time", "last_close", "first_open", "high_price", "low_price",
              "prev_close_price", "amount", "volume")
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(fields)
        writer.writerows(
            (row["symbol"], f"{day_iso} {row['source_last_tick_time']}", row["last_price"],
             row["open_price"], row["high_price"], row["low_price"], row["prev_close_price"],
             row["turnover"], row["volume"])
            for row in transactions
        )
    codes = tuple(row["symbol"] for row in transactions)
    source = collect_a_share_auction(SimpleNamespace(trade_date=day, stage_id="STAGE_0925"),
                                    codes=codes, python_path="unused", shared_root=tmp_path, auction_root=tmp_path)
    assert source.status == "READY"
    assert len(source.rows) == 146
    assert tuple(row["code"] for row in source.rows) == codes
    assert all(row["update_time"] == f"{day_iso} 09:25:00" and row["is_open_call_auction_match"]
               for row in source.rows)
    assert "route=a_share_exact_date_auction_transaction" in source.source_evidence
    assert f"auction_csv_sha256={sha256(path.read_bytes()).hexdigest()}" in source.source_evidence


def test_native_opening_never_uses_the_live_futu_or_minute_routes(monkeypatch):
    monkeypatch.setenv("V4_R21_STAGE_A_SCOPE", json.dumps({
        "owner_manifest_sha256": "d" * 64,
        "stages": ["STAGE_0930_0935"],
        "effective_at": "2026-12-10T00:00:00+08:00",
    }))
    opening = datetime.fromisoformat("2026-12-10T09:25:00+08:00")
    assert futu_stage_role(opening) is None
    assert owner_pin("2026-12-10", "STAGE_0925") is None
