"""Shared-owner handoff preserves the original publication and reports transfer failures."""
import json
from types import SimpleNamespace

import pytest

from ops import r21_research_display_delivery as delivery
from ops import refresh_research_preselection as refresh


@pytest.mark.parametrize(("code", "instrument"), [
    ("510050", "510050.SH"), ("159915", "159915.SZ"), ("832491", "832491.BJ"),
    ("600015", "600015.SH"), ("300015", "300015.SZ"),
])
def test_exact_exchange_for_admitted_hourly_instrument(code, instrument):
    assert delivery._official_symbol(code) == instrument


def test_unknown_exchange_is_never_fabricated():
    with pytest.raises(ValueError, match="EXCHANGE_UNBOUND"):
        delivery._official_symbol("990001")


def test_cli_separates_original_owner_publication_and_failed_required_handoff(tmp_path, monkeypatch, capsys):
    artifact = {"pool_id": "research", "source_role": "VERIFIED_HOURLY_RESEARCH",
                "source_sha256": "a" * 64, "rows": [{"symbol": "A.300015"}]}
    monkeypatch.setattr(refresh, "build_hourly_research_pool", lambda *_, **__: artifact)
    monkeypatch.setattr(refresh, "PreselectionPoolStore", lambda _: SimpleNamespace(
        materialize=lambda _: {"sha256": "b" * 64}))
    monkeypatch.setenv("V4_R21_D1_RESEARCH_DISPLAY_HOME", str(tmp_path))

    def fail(*_):
        raise ValueError("OWNER_TRANSFER_UNBOUND")

    monkeypatch.setattr(delivery, "deliver_research_display", fail)
    args = ["--data-root", str(tmp_path), "--date", "20261210"]
    assert refresh.main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "PARTIAL"
    assert result["source_owner_status"] == "SUCCEEDED"
    assert result["publication"]["sha256"] == "b" * 64
    assert result["r21_research_display"] == {"status": "CANNOT_CONFIRM", "reason": "OWNER_TRANSFER_UNBOUND"}

    monkeypatch.delenv("V4_R21_D1_RESEARCH_DISPLAY_HOME")
    assert refresh.main(args) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "SUCCEEDED"
