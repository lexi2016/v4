"""Research waits for its exact eligible staged owner member within the natural claim."""
from datetime import datetime
from hashlib import sha256

import pytest

from v4_core.config import V4Config
from v4_core.contracts.workflows import SAFE
from v4_core.runner import native_capture, plan_native_owner
from v4_core.runner.native_capture import REAL_CAPTURE, STAGING_SCHEMA, ZSXQ_CAPTURE_OWNER
from v4_core.runner.state import json_bytes


DAY = "2026-12-10"
ROLE = "research/0900"


def when(clock):
    return datetime.fromisoformat(f"{DAY}T{clock}+08:00")


@pytest.fixture
def lane(tmp_path, monkeypatch):
    config = V4Config(tmp_path, tmp_path / "data", tmp_path / "data/state.db",
                      tmp_path / "data/bars", tmp_path / "logs", api_port=18874, enable_native_workflows=True)
    monkeypatch.setattr(native_capture, "require_capture_config", lambda *_args, **_kwargs: None)
    adapters = plan_native_owner.NativePlanOwners(config, calendar=object(), clock=lambda: when("09:00:30"),
                                                   require_scope=lambda *_args, **_kwargs: None)
    spec = {"task": "hourly_research", "execution_date": DAY, "scheduled_for": when("09:00:00").isoformat()}
    staging = config.data_dir / "native_inputs" / DAY / "staged"
    staging.mkdir(parents=True)
    return adapters, spec, staging


def stage(folder, *, role=ROLE, observed="08:35:50", source="08:30:12", member_date=DAY, tamper=False):
    member = {"capture_mode": REAL_CAPTURE, "trade_date": member_date, "role": role, **SAFE,
              "observed_at": when(observed).isoformat(), "source_timestamp": when(source).isoformat()}
    raw = json_bytes(member)
    digest = sha256(raw).hexdigest()
    (folder / f"source_{digest}.json").write_bytes(raw if not tamper else raw + b" ")
    index = {"schema": STAGING_SCHEMA, "trade_date": DAY, "capture_mode": REAL_CAPTURE,
             "capture_owner": ZSXQ_CAPTURE_OWNER, **SAFE,
             "sources": {role: {"path": f"source_{digest}.json", "sha256": digest}}}
    raw_index = json_bytes(index)
    (folder / f"{sha256(raw_index).hexdigest()}.json").write_bytes(raw_index)


def test_missing_research_member_waits_and_valid_input_is_ready(lane):
    adapters, spec, folder = lane
    assert adapters.resolve_source(spec, when("09:00:30"), "NATURAL").status == "WAITING_INPUT"
    stage(folder)
    assert adapters.resolve_source(spec, when("09:00:30"), "NATURAL").status == "READY"


@pytest.mark.parametrize("source", [
    {"role": "research/0800"}, {"member_date": "2026-12-09"}, {"observed": "09:00:31"},
    {"observed": "09:01:00", "source": "09:00:01"}, {"tamper": True},
])
def test_invalid_or_unobservable_research_member_does_not_claim(lane, source):
    adapters, spec, folder = lane
    stage(folder, **source)
    assert adapters.resolve_source(spec, when("09:00:30"), "NATURAL").status == "WAITING_INPUT"


def test_same_role_is_never_claimed_after_natural_window(lane):
    adapters, spec, folder = lane
    stage(folder)
    assert adapters.resolve_source(spec, when("09:02:00"), "NATURAL").status == "BLOCKED"


def test_0800_combined_owner_waits_for_both_eligible_sources(lane, monkeypatch):
    adapters, _, _ = lane
    daily = "workbench/hk-daily"
    membership = "announcements/connect-membership"
    roles = (daily, membership)
    monkeypatch.setattr(adapters, "_domain_scope", lambda *_: (roles, ()))
    monkeypatch.setattr(adapters, "owner_factory", lambda _: object())
    ready = {membership}
    monkeypatch.setattr(adapters, "_domain_input", lambda _owner, role, *_args:
                        (None, "a" * 64, False) if role in ready else (None, None, False))

    pending = adapters._resolve_domains("preopen_market_inputs", when("08:00:00"), when("08:00:40"), "NATURAL", None)
    assert pending.status == "WAITING_INPUT"
    assert daily in pending.reason
    ready.add(daily)
    both = adapters._resolve_domains("preopen_market_inputs", when("08:00:00"), when("08:01:59"), "NATURAL", None)
    assert both.status == "READY"
    expired = adapters._resolve_domains("preopen_market_inputs", when("08:00:00"), when("08:02:00"), "NATURAL", None)
    assert expired.status == "BLOCKED"
