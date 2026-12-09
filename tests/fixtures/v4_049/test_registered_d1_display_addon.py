"""Smoke the registered staging and owner checks before attaching display data."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from v4_core.contracts.workflows import SAFE, aware_timestamp
from v4_core.runner import native_capture
from v4_core.runner.state import json_bytes


DAY = "2026-12-10"
SIGNAL = "2026-12-09"
OBSERVED = "2026-12-10T02:10:00+08:00"
PINS_ENV = "V4_R21_D1_DISPLAY_PINS"
A_SHA = "a" * 64
HK_SHA = "b" * 64


def pin(value):
    return sha256(json_bytes(value)).hexdigest()


@pytest.fixture
def envelope():
    def pool(market, symbol, source_sha256):
        return {"rows": [{"symbol": symbol, "source_merge_role": "SOURCE_ONLY",
            "stage_selection_eligible": False}], "market": market, "source_binding": {
            "source_sha256": source_sha256, "signal_date": SIGNAL,
        }}

    native = {
        "a_share_main_pool": pool("A", "300015.SZ", A_SHA),
        "hk_connect_pool": pool("HK", "00700.HK", HK_SHA),
    }
    display = {"target_date": DAY, "signal_date": SIGNAL, "manifest_sha256": "f" * 64,
        "groups": {**deepcopy(native), "a_d1_stage7_fenshi_review_pool": {
            "market": "A", "rows": [{"symbol": "002843.SZ", "source_merge_role": "SOURCE_ONLY",
                "stage_selection_eligible": False}],
        }}, **SAFE}
    proof = {"target_date": DAY, "signal_date": SIGNAL, "observed_at": OBSERVED,
        "records": {"shared:manifest.json": {"sha256": "f" * 64, "bytes": 1}}, **SAFE}
    source = {"trade_date": DAY, "role": "pool/d1", "observed_at": OBSERVED,
        "d1_preparation": True, "native_d1_inputs": {}, "shared_display_admission": {
            "schema": "v4.d1.registered_display_projection.v1", "display": display, "proof": proof,
            "prior_member_sha256": "c" * 64, **SAFE,
        }, **SAFE}
    profile = {"member_sha256": pin(source), "display_sha256": pin(display),
        "original_refs_sha256": pin(proof["records"]), "refs_count": 1, "prior_member_sha256": "c" * 64,
        "target_date": DAY, "signal_date": SIGNAL}
    return source, native, profile


def admit(source):
    return native_capture.registered_d1_display(source, DAY, pin(source))


def test_registered_payload_uses_derived_data_only(envelope, monkeypatch):
    source, native, profile = envelope
    monkeypatch.setenv(PINS_ENV, json.dumps(profile))
    display = admit(source)
    assert display == source["shared_display_admission"]["display"]
    assert native_capture.attach_registered_d1_display(
        {"pools": native, "cannot_confirm": []}, source, DAY, SIGNAL, pin(source)
    )["shared_display"] == display
    assert len(native) == 2


@pytest.mark.parametrize("corruption", ["unarmed", "member", "original-refs", "prior-member", "target-age", "live-lane", "false-stage7"])
def test_registered_payload_rejects_wrong_assets(envelope, monkeypatch, corruption):
    source, native, profile = envelope
    if corruption == "unarmed":
        monkeypatch.delenv(PINS_ENV, raising=False)
    if corruption == "member":
        profile["member_sha256"] = "0" * 64
    if corruption == "original-refs":
        profile["original_refs_sha256"] = "0" * 64
    if corruption == "prior-member":
        profile["prior_member_sha256"] = "0" * 64
    if corruption == "target-age":
        profile["signal_date"] = "2026-12-08"
    if corruption == "live-lane":
        native["a_share_main_pool"]["source_binding"]["source_sha256"] = "0" * 64
    if corruption == "false-stage7":
        group = source["shared_display_admission"]["display"]["groups"]["a_d1_stage7_fenshi_review_pool"]
        group["rows"][0]["stage_selection_eligible"] = True
        profile["member_sha256"] = pin(source)
        profile["display_sha256"] = pin(source["shared_display_admission"]["display"])
    if corruption != "unarmed":
        monkeypatch.setenv(PINS_ENV, json.dumps(profile))
    if corruption == "live-lane":
        result = native_capture.attach_registered_d1_display(
            {"pools": native, "cannot_confirm": []}, source, DAY, SIGNAL, pin(source))
        assert "shared_display" not in result
        assert result["rejected_pools"]["shared_display"] == "D1_SHARED_DISPLAY_BASE_POOL_DIVERGES:a_share_main_pool"
        assert result["pools"] == native
    else:
        with pytest.raises(ValueError, match="D1_REGISTERED_DISPLAY_"):
            admit(source)


def test_old_intake_has_no_projection_and_preserves_existing_data(monkeypatch):
    monkeypatch.delenv(PINS_ENV, raising=False)
    projection = native_capture.registered_d1_display({"trade_date": DAY}, DAY, "d" * 64)
    assert projection is None
