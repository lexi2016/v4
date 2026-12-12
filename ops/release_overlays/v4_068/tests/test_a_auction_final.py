from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
import json

import pytest




@pytest.fixture
def harness(tmp_path, monkeypatch):
    from infrastructure import a_auction_final as contract
    from stage_center import candidate_input
    from stage_center.acquisition import AcquisitionPlan

    date = "20261214"
    edge, cutoff, hub = contract.auction_clocks(date)
    clock = [edge - timedelta(seconds=10)]
    actual_write = contract.SafeRoot.write_bytes
    actual_read = contract._read_stamped_ack
    simulated_stamps = {}

    def write_with_simulated_stamp(store, relative, raw, **kwargs):
        result = actual_write(store, relative, raw, **kwargs)
        if relative.endswith(".observed.json"):
            _, kernel_ns = actual_read(store, relative)
            simulated_stamps[(store.root, relative, kernel_ns)] = contract._epoch_ns(clock[0])
        return result

    def read_simulated_stamp(store, relative):
        raw, kernel_ns = actual_read(store, relative)
        return raw, simulated_stamps[(store.root, relative, kernel_ns)]

    monkeypatch.setattr(contract.SafeRoot, "write_bytes", write_with_simulated_stamp)
    monkeypatch.setattr(contract, "_read_stamped_ack", read_simulated_stamp)

    def sleep(seconds):
        clock[0] += timedelta(seconds=seconds)

    candidate = SimpleNamespace(trade_date=date, current_sha256="a" * 64, run_id="controlled",
                                codes=("A.000001", "A.600000", "A.300750"))

    def read_input(root, trade_date, expected_current_sha256=None):
        assert trade_date == date
        assert expected_current_sha256 in (None, candidate.current_sha256)
        return candidate

    monkeypatch.setattr(candidate_input, "read_candidate_input", read_input)
    config = dict(a_auction_root=str(tmp_path), candidate_acquisition_root=str(tmp_path), safety=contract.FLAGS)
    plan = AcquisitionPlan(date, "STAGE_0925", ("A_SHARE","HK_CONNECT"), candidate, None, "frozen_hk")

    def batch(name, rows=None, seconds=2):
        at = edge + timedelta(seconds=seconds)
        if rows is None:
            rows = [dict(code=code, trade_date=date, is_virtual=False, is_final_auction_match=True,
                         market_event_time=edge.isoformat(), data_available_at=at.isoformat(),
                         ts_code=code[2:] + (".SH" if code.startswith("A.6") else ".SZ"),
                         auction_price_0925=11.0, preclose=10.0, auction_open_gap_pct=10.0,
                         auction_volume_shares=100000, auction_amount_rmb=200000000.0,
                         snapshot_ts_bjt=at.isoformat())
                    for code in candidate.codes]
        return dict(provider=name, trade_date=date, market="A_SHARE",
                    source_authority="controlled fixture only", provider_batch_id=name + "-test", rows=rows)

    def provider(name, seconds=2, transform=None):
        class Adapter:
            def final_auction_batch(self, codes, **binding):
                assert codes == candidate.codes
                assert binding == dict(trade_date=date, market_event_time=edge, deadline=cutoff)
                result = batch(name, seconds=seconds)
                clock[0] = edge + timedelta(seconds=seconds)
                return result if transform is None else transform(result)
        return name, Adapter()

    def capture(providers=None):
        return contract.precapture_final_a_opening(config, date, sleep=sleep, now=lambda: clock[0], providers=providers)

    def collect():
        return contract.collect_stage_final(tmp_path, plan, sleep=sleep, now=lambda: clock[0])

    return SimpleNamespace(**locals())


@pytest.mark.parametrize("name", ("TDX", "FUTU"))
def test_exact_positive_and_same_batch_hub_deadlines(harness, name):
    h = harness
    captured = h.capture([h.provider(name, seconds=17)])
    assert captured["status"] == h.contract.READY
    assert captured["market_event_time"].endswith("09:25:00+08:00")
    assert captured["data_available_at"].endswith("09:25:17+08:00")
    h.clock[0] = h.cutoff
    source = h.collect()
    assert source.status == "READY" and len(source.rows) == len(h.candidate.codes)
    from stage_center.runner import _project_raw_rows
    rows = _project_raw_rows(source.rows, trade_date=h.date, stage_id="STAGE_0925", market="A_SHARE")
    assert len(rows) == 3 and rows[0]["prev_close_price"] == 10.0
    assert h.contract.evidence_matches_admission(h.tmp_path, h.candidate, source.source_evidence)
    assert not h.contract.evidence_matches_admission(h.tmp_path, h.candidate, ("native_snapshot_contract=V4_A_OPENING_NATIVE_SNAPSHOT_V1",))
    h.clock[0] = h.hub
    hub = h.contract.read_hub_auction_admission(h.tmp_path, h.candidate, lambda: h.clock[0])
    assert hub["batch_id"] == captured["batch_id"] == hub["batch_sha256"]
    assert hub["hub_observed_at"].endswith("09:25:30+08:00")
    h.clock[0] += timedelta(microseconds=1)
    with pytest.raises(ValueError, match=h.contract.BLIND):
        h.contract.read_hub_auction_admission(h.tmp_path, h.candidate, lambda: h.clock[0])
    assert h.collect().status == "CANNOT_CONFIRM"


def test_primary_rejected_then_backup_before_deadline(harness):
    h = harness
    def unverified(batch):
        batch["rows"][0]["is_final_auction_match"] = False
        return batch
    captured = h.capture([h.provider("TDX", transform=unverified), h.provider("FUTU", seconds=5)])
    assert captured["batch"]["provider"] == "FUTU"
    assert h.collect().status == "READY"


@pytest.mark.parametrize("method", ["late", "proxy_time", "cross_market", "incomplete", "duplicate", "no_provider"])
def test_unverified_routes_fail_sticky_without_legacy_fallback(harness, method):
    h = harness
    def rejected(batch):
        if method == "proxy_time":
            batch["rows"][0]["market_event_time"] = (h.edge + timedelta(seconds=1)).isoformat()
        if method == "cross_market":
            batch["rows"][0]["code"] = "HK.00700"
        if method == "incomplete":
            batch["rows"].pop()
        if method == "duplicate":
            batch["rows"][1] = batch["rows"][0]
        return batch

    routes = [] if method == "no_provider" else [h.provider("TDX", seconds=19 if method == "late" else 2, transform=rejected)]
    result = h.capture(routes)
    assert result["status"] == h.contract.BLIND
    assert "batch_sha256" not in result
    if method == "no_provider":
        assert result["reason"] == "BLOCKED_AUTHENTIC_PROVIDER"
    again = h.capture([h.provider("FUTU")])
    assert again["receipt_sha256"] == result["receipt_sha256"] and again["write_performed"] is False
    collected = h.collect()
    assert not collected.rows and collected.status == "CANNOT_CONFIRM"
    with pytest.raises(ValueError, match=h.contract.BLIND):
        h.contract.read_hub_auction_admission(h.tmp_path, h.candidate, lambda: h.clock[0])
    assert not list(h.tmp_path.rglob("*.tmp"))


def test_stage_observes_no_owner_until_exact_deadline(harness):
    h = harness
    h.clock[0] = h.edge + timedelta(seconds=5)
    source = h.collect()
    assert h.clock[0] == h.cutoff and source.status == "CANNOT_CONFIRM"
    obs, receipt = h.contract.stage_admission(h.tmp_path, h.candidate)
    assert obs["observed_at"].endswith("09:25:18+08:00")
    assert receipt is None and obs["status"] == h.contract.BLIND


def test_tampered_owner_after_stage_receipt_rejected(harness):
    h = harness
    captured = h.capture([h.provider("TDX")])
    source = h.collect()
    assert source.status == "READY"
    path = Path(captured["receipt_path"])
    payload = json.loads(path.read_text())
    payload["batch"]["rows"][0]["auction_price_0925"] = 99
    path.write_text(json.dumps(payload))
    assert not h.contract.evidence_matches_admission(h.tmp_path, h.candidate, source.source_evidence)
    with pytest.raises(ValueError, match="AUCTION_FINAL_BATCH_SHA_MISMATCH"):
        h.contract.read_hub_auction_admission(h.tmp_path, h.candidate, lambda: h.clock[0])


def test_live_registry_routes_only_current_a_to_new_leaf(harness, monkeypatch):
    from stage_center import live_collectors
    from infrastructure import a_auction_final
    from dataclasses import replace
    h = harness
    seen = []
    monkeypatch.setattr(a_auction_final, "collect_stage_final", lambda root, plan: seen.append(("final_a", root, plan)))
    monkeypatch.setattr(live_collectors, "collect_a_share_auction", lambda plan, **kw: seen.append(("historic_a", plan, kw)))
    monkeypatch.setattr(live_collectors, "collect_hk_auction", lambda plan, **kw: seen.append(("original_hk", plan, kw)))
    routes = live_collectors.production_collectors(h.plan, python_path="/unused", shared_root=h.tmp_path,
                                                  a_auction_root="controlled_a_only", hk_auction_root="controlled_hk_only")
    routes["A_SHARE"](h.plan, "A_SHARE")
    old = replace(h.plan, historical_backfill=True)
    routes["A_SHARE"](old, "A_SHARE")
    routes["HK_CONNECT"](h.plan, "HK_CONNECT")
    assert [item[0] for item in seen] == ["final_a", "historic_a", "original_hk"]
    assert seen[-1][2]["auction_root"] == "controlled_hk_only"


@pytest.mark.parametrize("field,clock_suffix", [("market_event_time", "09:25:00.000000001+08:00"),
                                               ("data_available_at", "09:25:18.000000001+08:00")])
def test_nonzero_submicrosecond_after_bound_fails_closed(harness, field, clock_suffix):
    h = harness
    def drift(batch):
        batch["rows"][0][field] = "2026-12-14T" + clock_suffix
        return batch
    proof = h.capture([h.provider("TDX", seconds=17, transform=drift)])
    assert proof["status"] == h.contract.BLIND
    assert "AUCTION_CLOCK_SUBMICROSECOND_UNSUPPORTED" in proof["provider_errors"][0]


@pytest.mark.parametrize("stalled", ("receipt.json", "stage_observation.json"))
def test_disk_stall_cannot_publish_positive_after_deadline(harness, monkeypatch, stalled):
    h = harness
    write = h.contract.SafeRoot.write_bytes

    def slow_write(self, relative, raw, **kwargs):
        result = write(self, relative, raw, **kwargs)
        if relative.rsplit("/",1)[-1] == stalled:
            h.clock[0] = h.cutoff + timedelta(microseconds=1)
        return result

    monkeypatch.setattr(h.contract.SafeRoot, "write_bytes", slow_write)
    owner = h.capture([h.provider("TDX", seconds=17)])
    if stalled == "receipt.json":
        assert owner["status"] == h.contract.BLIND
        assert owner["reason"] == "AUCTION_FINAL_DURABLE_COMMIT_AFTER_DEADLINE"
    h.clock[0] = max(h.clock[0], h.edge + timedelta(seconds=17))
    source = h.collect()
    assert source.status == "CANNOT_CONFIRM" and not source.rows
    assert not list(h.tmp_path.rglob("stage_observation.json.seal.json.observed.json"))
    with pytest.raises(ValueError, match=h.contract.BLIND):
        h.contract.read_hub_auction_admission(h.tmp_path, h.candidate, lambda: h.hub)


def test_live_builder_preserves_verified_previous_close(harness):
    h = harness
    h.capture([h.provider("TDX")])
    source = h.collect()
    from stage_center.live_collectors import production_selection_builders
    raw = dict(artifact_sha256="b"*64, cutoff_at="09:25:05", status="READY", source_evidence=source.source_evidence,
               requested_rows=3, missing_symbols=(), cannot_confirm=())
    selected = production_selection_builders("STAGE_0925")["A_SHARE"](source, h.plan, raw)
    assert len(selected["rows"]) == 3
    assert {row["prev_close_price"] for row in selected["rows"]} == {10.0}


@pytest.mark.parametrize("text", ("2026-12-14t09:25:18.000000001+08:00",
                                  "2026-12-14X09:25:18.000000001+08:00",
                                  "20261214T092518.000000001+0800"))
def test_noncanonical_offset_clock_fails_closed(harness, text):
    with pytest.raises(ValueError, match="AUCTION_CLOCK_FORMAT_INVALID"):
        harness.contract._clock(text)


def test_verified_raw_roundtrip_requires_matching_values(harness):
    h = harness
    h.capture([h.provider("TDX")])
    source = h.collect()
    from stage_center.runner import _project_raw_rows
    actual = _project_raw_rows(source.rows, trade_date=h.date, stage_id="STAGE_0925", market="A_SHARE")
    assert h.contract.evidence_matches_admission(h.tmp_path, h.candidate, source.source_evidence, raw_rows=actual)
    altered = (dict(actual[0], turnover=1.0), *actual[1:])
    assert not h.contract.evidence_matches_admission(h.tmp_path, h.candidate, source.source_evidence, raw_rows=altered)


@pytest.mark.parametrize("field", ["ts_code", "auction_price_0925", "preclose", "auction_open_gap_pct",
                                   "auction_volume_shares", "auction_amount_rmb", "snapshot_ts_bjt"])
def test_missing_one_final_contract_field_blocks_each_full_batch(harness, field):
    def missing(batch):
        batch["rows"][0].pop(field)
        return batch
    proof = harness.capture([harness.provider("TDX", transform=missing)])
    assert proof["status"] == harness.contract.BLIND and "batch" not in proof


@pytest.mark.parametrize("bad", ["gap", "snapshot_before_event", "snapshot_after_availability"])
def test_final_capture_value_and_provenance_conflicts_block(harness, bad):
    h = harness
    def wrong(batch):
        first = batch["rows"][0]
        if bad == "gap":
            first["auction_open_gap_pct"] = 90.0
        else:
            offset = -1 if bad == "snapshot_before_event" else 15
            first["snapshot_ts_bjt"] = (h.edge + timedelta(seconds=offset)).isoformat()
        return batch
    assert h.capture([h.provider("TDX", transform=wrong)])["status"] == h.contract.BLIND


def test_terminal_stage_seal_atomic_delay_cannot_admit_concurrent_hub_or_reopen(harness, monkeypatch):
    h = harness
    h.capture([h.provider("TDX")])
    h.clock[0] = h.cutoff - timedelta(microseconds=1)
    write = h.contract.SafeRoot.write_bytes
    attempted_read = []

    def storage_delay(self, relative, raw, **kwargs):
        saved = write(self, relative, raw, **kwargs)
        if relative.endswith("/stage_observation.json.seal.json"):
            h.clock[0] = h.cutoff + timedelta(microseconds=1)
            # Consumer arrives while the committed bytes are visible, before the
            # clock check. The shared lock forces fail-closed under contention.
            with pytest.raises(ValueError, match=h.contract.BLIND):
                h.contract.read_hub_auction_admission(h.tmp_path, h.candidate, lambda: h.hub)
            attempted_read.append(True)
        return saved

    monkeypatch.setattr(h.contract.SafeRoot, "write_bytes", storage_delay)
    assert h.collect().status == "CANNOT_CONFIRM" and attempted_read == [True]
    assert list(h.tmp_path.rglob("stage_observation.json.seal.json.late.json"))
    assert not list(h.tmp_path.rglob("stage_observation.json.seal.json.observed.json"))
    for _ in range(2):
        with pytest.raises(ValueError, match="AUCTION_DURABLE_SEAL_AFTER_DEADLINE"):
            h.contract.read_hub_auction_admission(h.tmp_path, h.candidate, lambda: h.hub)
        assert h.collect().status == "CANNOT_CONFIRM"


def test_terminal_visibility_receipt_stall_stays_blind(harness, monkeypatch):
    h = harness
    h.capture([h.provider("TDX")])
    h.clock[0] = h.cutoff - timedelta(microseconds=1)
    write = h.contract.SafeRoot.write_bytes

    def storage_delay(self, relative, raw, **kwargs):
        result = write(self, relative, raw, **kwargs)
        if relative.endswith("/stage_observation.json.seal.json.observed.json"):
            h.clock[0] = h.cutoff + timedelta(microseconds=1)
        return result

    monkeypatch.setattr(h.contract.SafeRoot, "write_bytes", storage_delay)
    assert h.collect().status == "CANNOT_CONFIRM"
    with pytest.raises(ValueError, match="AUCTION_DURABLE_SEAL_AFTER_DEADLINE"):
        h.contract.read_hub_auction_admission(h.tmp_path, h.candidate, lambda: h.hub)


@pytest.mark.parametrize("placement", ["late", "early"])
def test_interruption_immediately_after_atomic_ack_uses_kernel_stamp(harness, monkeypatch, placement):
    h = harness
    h.capture([h.provider("TDX")])
    h.clock[0] = h.cutoff - timedelta(microseconds=10)
    normal_write = h.contract.SafeRoot.write_bytes

    class InterruptedStorage(BaseException):
        pass

    def interrupt_after_rename(store, relative, raw, **kwargs):
        if relative.endswith("/stage_observation.json.seal.json.observed.json"):
            if placement == "late":
                h.clock[0] = h.cutoff + timedelta(microseconds=1)
            normal_write(store, relative, raw, **kwargs)
            raise InterruptedStorage
        return normal_write(store, relative, raw, **kwargs)

    monkeypatch.setattr(h.contract.SafeRoot, "write_bytes", interrupt_after_rename)
    with pytest.raises(InterruptedStorage):
        h.collect()
    assert not list(h.tmp_path.rglob("stage_observation.json.seal.json.late.json"))
    h.clock[0] = h.hub
    if placement == "late":
        with pytest.raises(ValueError, match="AUCTION_DURABLE_SEAL_AFTER_DEADLINE"):
            h.contract.read_hub_auction_admission(h.tmp_path, h.candidate, lambda: h.hub)
    else:
        result = h.contract.read_hub_auction_admission(h.tmp_path, h.candidate, lambda: h.hub)
        assert result["status"] == h.contract.READY


def test_kernel_ack_one_nanosecond_after_cutoff_is_refused(harness, monkeypatch):
    h = harness
    h.capture([h.provider("TDX")])
    h.clock[0] = h.cutoff - timedelta(microseconds=10)
    simulated_read = h.contract._read_stamped_ack

    def read_at_plus_one_ns(store, relative):
        raw, stamp = simulated_read(store, relative)
        if relative.endswith("/stage_observation.json.seal.json.observed.json"):
            stamp = h.contract._epoch_ns(h.cutoff) + 1
        return raw, stamp

    monkeypatch.setattr(h.contract, "_read_stamped_ack", read_at_plus_one_ns)
    assert h.collect().status == "CANNOT_CONFIRM"
    with pytest.raises(ValueError, match="AUCTION_DURABLE_SEAL_AFTER_DEADLINE"):
        h.contract.read_hub_auction_admission(h.tmp_path, h.candidate, lambda: h.hub)


@pytest.mark.parametrize(("field", "ts_code"), [("SZ", "000001.SH"), ("SH", "600000.SZ"),
                                             ("SZ", "300750.BJ")])
def test_source_suffix_must_agree_with_canonical_a_exchange(harness, field, ts_code):
    h = harness

    def bad_exchange(batch):
        for row in batch["rows"]:
            if row["ts_code"].endswith(field) and row["ts_code"][:6] == ts_code[:6]:
                row["ts_code"] = ts_code
        return batch

    proof = h.capture([h.provider("TDX", transform=bad_exchange)])
    assert proof["status"] == h.contract.BLIND
    assert "AUCTION_FINAL_TS_CODE_UNBOUND" in proof["provider_errors"][0]


def test_exchange_partition_covers_both_owners_pinned_security_families():
    from contracts.a_share_code import PREFIXES
    from infrastructure import a_auction_final as contract
    assert set(contract._A_EXCHANGE) == PREFIXES
    assert contract._A_EXCHANGE["92"] == "BJ"


@pytest.mark.parametrize("placement", ["late", "early"])
def test_actual_apfs_ack_stamp_after_interrupted_atomic_rename(tmp_path, monkeypatch, placement):
    from time import sleep
    from infrastructure import a_auction_final as contract

    store = contract.SafeRoot(tmp_path)
    relative = "published.seal.json"
    deadline = contract._wall_now() + timedelta(milliseconds=400)
    actual_write = contract.SafeRoot.write_bytes
    actual_rename_bounds = []

    class InterruptedStorage(BaseException):
        pass

    def interrupt_after_rename(root, path, raw, **kwargs):
        if path == relative + ".observed.json":
            if placement == "late":
                remaining = (deadline - contract._wall_now()).total_seconds()
                sleep(max(remaining, 0) + 0.01)
            before = contract.time_ns()
            actual_write(root, path, raw, **kwargs)
            actual_rename_bounds.extend((before, contract.time_ns()))
            raise InterruptedStorage
        return actual_write(root, path, raw, **kwargs)

    monkeypatch.setattr(contract.SafeRoot, "write_bytes", interrupt_after_rename)
    with pytest.raises(InterruptedStorage):
        contract._publish_seal(store, relative, dict(synthetic=True), contract._wall_now, deadline)
    ack, kernel_ns = contract._read_stamped_ack(store, relative + ".observed.json")
    assert json.loads(ack)["observed_at"]
    assert actual_rename_bounds[0] <= kernel_ns <= actual_rename_bounds[1]
    assert not (tmp_path / (relative + ".late.json")).exists()
    if placement == "late":
        assert kernel_ns > contract._epoch_ns(deadline)
        with pytest.raises(ValueError, match="AUCTION_DURABLE_SEAL_AFTER_DEADLINE"):
            contract._read_seal(store, relative, deadline)
    else:
        assert kernel_ns <= contract._epoch_ns(deadline)
        payload, _, committed = contract._read_seal(store, relative, deadline)
        assert payload == dict(synthetic=True) and contract._epoch_ns(committed) >= kernel_ns


@pytest.mark.parametrize("fault", ["missing", "virtual", "wrong_day", "wrong_clock", "timeout", "complete"])
def test_live_adapter_failover(harness, monkeypatch, fault):
    h = harness
    from infrastructure import stage_quote_provider, futu_quote_provider
    log = []
    class Primary:
        def prepare(self): log.append("prepare")
        def close(self): log.append("close")
        def snapshot(self, *args, **kw):
            log.append("tdx")
            raise TimeoutError
    class Backup(Primary):
        def snapshot(self, chunk, **kw):
            log.append("futu")
            h.clock[0] = h.edge + timedelta(seconds=19 if fault == "timeout" else 2)
            rows = h.batch("FUTU")["rows"]
            for r in rows:
                code, exchange = r["ts_code"].split(".")
                r.update(code=exchange+"."+code, is_virtual=False, provider_batch_id="test-only")
            if fault == "missing": rows[0].pop("is_final_auction_match")
            if fault == "virtual": rows[0]["is_virtual"] = True
            if fault == "wrong_day": rows[0]["trade_date"] = "20261211"
            if fault == "wrong_clock": rows[0]["market_event_time"] = h.cutoff.isoformat()
            return dict(raw_rows=rows,source="FUTU_OPEND_READ_ONLY_SNAPSHOT")
    monkeypatch.setattr(h.contract, "_wall_now", lambda:h.clock[0])
    monkeypatch.setattr(stage_quote_provider, "TdxOpeningQuoteProvider", Primary)
    monkeypatch.setattr(futu_quote_provider, "FutuQuoteProvider", Backup)
    with h.contract.opening_providers(h.date) as providers:
        result = h.capture(providers)
    assert log == ["prepare","prepare","tdx","futu","close","close"]
    if fault == "complete":
        assert result["status"] == h.contract.READY and result["batch"]["provider"] == "FUTU"
    else:
        assert result["status"] == h.contract.BLIND


def test_weekend_and_duplicate_scope(harness):
    h = harness
    with h.contract.opening_providers("20261212") as providers:
        assert not providers
    h.candidate.codes = h.candidate.codes * 2
    with pytest.raises(ValueError, match="UNBOUND"):
        h.capture()


@pytest.mark.parametrize("flag", [None, True, 0, "false", "missing"])
def test_virtual_requires_explicit_false(harness, flag):
    def change(batch):
        row = batch["rows"][0]
        if flag == "missing":
            del row["is_virtual"]
        else:
            row["is_virtual"] = flag
        return batch
    h = harness
    assert h.capture([h.provider("TDX", transform=change)])["status"] == h.contract.BLIND


def test_full_scope_514(harness):
    h = harness
    h.candidate.codes = tuple(f"A.{600000+i}" for i in range(514))
    assert h.capture([h.provider("TDX")])["status"] == h.contract.READY
    rows = h.collect().rows
    assert tuple(row["code"] for row in rows) == h.candidate.codes
    assert all(row["is_virtual"] is False and row["is_final_auction_match"] is True for row in rows)


@pytest.mark.parametrize("fault", ["complete", "split", "missing", "virtual", "incomplete"])
def test_adapter_514(harness, fault):
    h = harness
    h.candidate.codes = tuple(f"A.{600000+i}" for i in range(514))
    replies = {r["code"]: r for r in h.batch("FUTU")["rows"]}
    chunks = []
    def snapshot(chunk, **kwargs):
        chunks.append(len(chunk))
        data = [dict(replies[c], code="SH."+c[2:], provider_batch_id="batch") for c in chunk]
        if len(chunks) == 3:
            if fault == "split": data[-1]["provider_batch_id"] = "other"
            if fault == "missing": del data[-1]["is_virtual"]
            if fault == "virtual": data[-1]["is_virtual"] = True
            if fault == "incomplete": data.pop()
        h.clock[0] = h.edge + timedelta(seconds=2)
        return dict(raw_rows=data, source="FUTU_OPEND_READ_ONLY_SNAPSHOT")
    provider = h.contract.FinalQuoteAdapter("FUTU", SimpleNamespace(snapshot=snapshot), lambda:h.clock[0])
    captured = h.capture([("FUTU", provider)])
    assert chunks == [200, 200, 114]
    if fault == "complete":
        assert captured["status"] == h.contract.READY
        assert h.collect().status == "READY"
        hub = h.contract.read_hub_auction_admission(h.tmp_path, h.candidate, lambda:h.clock[0])
        assert len(hub["rows"]) == 514
        assert all(r["is_virtual"] is False and r["is_final_auction_match"] is True for r in hub["rows"])
    else:
        assert captured["status"] == h.contract.BLIND


@pytest.mark.parametrize("fault", ["complete", "missing", "wrong_run", "wrong_count", "wrong_hash", "empty"])
def test_prep_readback(tmp_path, monkeypatch, fault):
    import ops._run_stage_center_nodes_parts as parts
    from stage_center import candidate_input
    monkeypatch.setattr(parts, "__path__", [str(Path(__file__).resolve().parents[1]/"patches/prep/ops/_run_stage_center_nodes_parts"), *parts.__path__])
    from ops._run_stage_center_nodes_parts import node_entry as node
    assert "patches/prep" in node.__file__
    scope = dict(Path=Path, Mapping=dict, _safe_flags=lambda:{}, PREP_NODE_ID="prep",
                 _calendar_gate=lambda *a,**k:dict(status="ELIGIBLE"))
    digest = "a"*64
    def materialize(root, day, *, preselection_source_root):
        assert preselection_source_root == root == tmp_path
        return dict(trade_date=day,status="READY",run_id="x",row_count=1,current_bytes_sha256=digest)
    def read(root, day, expected_current_bytes_sha256):
        assert expected_current_bytes_sha256 == digest
        if fault == "missing": raise FileNotFoundError
        return SimpleNamespace(current_bytes_sha256="b"*64 if fault=="wrong_hash" else digest,
                               run_id="y" if fault=="wrong_run" else "x", original_row_count=2 if fault=="wrong_count" else 1,
                               codes=[] if fault=="empty" else ["A.600000"])
    monkeypatch.setattr(candidate_input, "read_candidate_input", read)
    out = node._materialize_candidate_body(scope, dict(candidate_acquisition_root=str(tmp_path)),
                                          "20261214",materializer=materialize)
    assert out["status"] == ("READY" if fault=="complete" else "CANNOT_CONFIRM")
