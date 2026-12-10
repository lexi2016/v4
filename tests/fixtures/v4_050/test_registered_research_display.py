"""Read only the exact owner-lane display supplement visible at the requested time."""
from datetime import datetime
from hashlib import sha256

import pytest

from v4_core.contracts.workflows import SAFE
from v4_core.runner import native_capture
from v4_core.runner.state import json_bytes


DAY = "2026-12-10"
SIGNAL = "2026-12-09"
PRIOR = "a" * 64
ARTIFACT = "b" * 64
POOL = "a_share_research_recommendation_pool"


def instant(clock):
    return datetime.fromisoformat(f"{DAY}T{clock}+08:00")


@pytest.fixture
def staged(tmp_path):
    root = tmp_path / DAY / "research_display"
    root.mkdir(parents=True)
    row = {"market": "A", "symbol": "300015.SZ", "name": "爱尔眼科", "pool_rank": 1,
        "article_count": 1, "pool_score": 1, "rank": 1, "trade_date": DAY, "target_date": DAY,
        "signal_date": SIGNAL, "source_merge_role": "SOURCE_ONLY", "stage_selection_eligible": False,
        "recommendation_status": "WATCH_ONLY", **SAFE}
    group = {"market": "A", "status": "READY", "data_origin": "VERIFIED_HOURLY_RESEARCH",
        "rows": [row], "source_binding": {"artifact_sha256": ARTIFACT, "manifest_sha256": "c"*64,
            "receipt_sha256": "d"*64, "source_sha256": "e"*64, "role": "VERIFIED_HOURLY_RESEARCH",
            "target_date": DAY, "signal_date": SIGNAL, "stage_selection_eligible":False}, "cannot_confirm": []}
    payload = {"schema": "v4.d1.research_display_transfer.v1", "target_date": DAY, "signal_date": SIGNAL,
        "pool_id": POOL, "market": "A", "producer_id": "v3_5_hourly_research_window_v1",
        "observed_at": instant("09:00:40").isoformat(), "source_available_at": instant("09:00:37").isoformat(),
        "source_paths": ["research/hourly/live/20261209/0830.json", "research/hourly/live/20261210/0900.json"],
        "ancestor_artifact_sha256": [PRIOR], "group": group, **SAFE}
    return tmp_path, root, payload


def write(root, payload, *, corrupt=False, order=None):
    raw = json_bytes(payload)
    sha = sha256(raw).hexdigest()
    (root / f"{sha}.json").write_bytes(raw + (b" " if corrupt else b""))
    index = {"schema": "v4.d1.research_display_intake.v1", "target_date": DAY, "entries": [
        {"observed_at": payload["observed_at"], "sha256": sha}, *(order or ())], **SAFE}
    (root / "current.json").write_bytes(json_bytes(index))
    return sha


def test_read_only_exact_revision_after_availability(staged):
    base, root, payload = staged
    digest = write(root, payload)
    assert native_capture.read_registered_research_display(base, DAY, instant("08:50:00")) is None
    binding, returned_sha = native_capture.read_registered_research_display(base, DAY, instant("09:30:00"))
    assert returned_sha == digest and binding == payload


@pytest.mark.parametrize("bad", ["sha","date","market","future","selection","order","old-owner"])
def test_invalid_revision_never_replaces_the_published_lane(staged, bad):
    base, root, payload = staged
    if bad == "date":
        payload["target_date"] = "2026-12-09"
    elif bad == "market":
        payload["market"] = "HK"
    elif bad == "future":
        payload["source_available_at"] = instant("09:01:00").isoformat()
    elif bad == "selection":
        payload["group"]["rows"][0]["stage_selection_eligible"] = True
    elif bad == "old-owner":
        payload["producer_id"] = "unregistered"
    older = [{"observed_at": instant("08:50:00").isoformat(), "sha256":"4"*64}] if bad == "order" else None
    write(root, payload, corrupt=bad=="sha", order=older)
    with pytest.raises(ValueError):
        native_capture.read_registered_research_display(base, DAY, instant("09:30:00"))


def test_strict_research_only_advance_uses_verified_predecessor(staged):
    _, _, payload = staged
    advance = native_capture.research_display_advance
    assert advance(payload, prior_base_sha=PRIOR, previous=None)
    assert not advance(payload, prior_base_sha=ARTIFACT, previous=None)
    assert not advance(payload, prior_base_sha="9"*64, previous=None)
    assert not advance(payload, prior_base_sha=PRIOR, previous=payload)
    old_payload = {**payload, "group":{**payload["group"], "source_binding":{
        **payload["group"]["source_binding"], "artifact_sha256":PRIOR}},
      "source_paths":payload["source_paths"][:1], "source_available_at":instant("08:45:00").isoformat()}
    assert advance(payload, prior_base_sha=PRIOR, previous=old_payload)
    assert advance(payload, prior_base_sha=None, previous=old_payload)
    assert not advance(payload, prior_base_sha=ARTIFACT, previous=old_payload)
    unrelated = "9" * 64
    assert not advance(payload, prior_base_sha=unrelated, previous=old_payload)
    unproved = {**payload, "ancestor_artifact_sha256":[]}
    assert not advance(unproved, prior_base_sha=PRIOR, previous=old_payload)
