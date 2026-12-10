"""Carry exact Stage7 coverage through the actual native D1 consumer."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys

import pytest


def replay(root, scenario):
    from v4_core.runner.native_d1 import stage7_supplement

    fixture = Path(__file__).resolve().parents[1] / "v4_054/test_stage7_registered_mailbox_carry.py"
    spec = importlib.util.spec_from_file_location("registered_stage7_v4_054_fixture", fixture)
    prior = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prior)
    with pytest.MonkeyPatch.context() as patch:
        owner, original, calendar, mailbox = prior.registered_stage(root, patch)
        if scenario != 'complete':
            from v4_core.runner import plan_native_owner as plan
            from v4_core.runner.plan_dispatch import TaskContext

            plan_owner = plan.NativePlanOwners(owner.config, calendar=calendar,
                clock=lambda: prior.at("15:02:04"), owner_factory=lambda _: owner)
            patch.setattr(plan_owner, "_stage7_primary_pin", lambda day: original["publication_id"])
            mailbox.unlink()
            entered_legacy = []
            patch.setattr(plan, "_carry_stage7_from_verified_shared_store",
                          lambda *args: entered_legacy.append(True))

            # Exercise the registered absence and the historical fallback trigger.
            context = TaskContext(prior.DAY, "dynamic:stage7_carry:close-stage", "stage7_carry",
                prior.at("15:02:00"), None, None, "carry-test", "NATURAL", "d" * 64,
                (), None, lambda: None)
            assert plan_owner.carry_stage7(context).status == "FAILED"
            assert not entered_legacy
            if scenario == "direct_native_marker":
                from v4_core.runner import workflow_owner as workflow

                stock_source = owner._source
                entered_direct = []
                def source_with_native_marker(*args, **kwargs):
                    source, digest = stock_source(*args, **kwargs)
                    evidence = {**source["upstream_evidence"], "A": {"status": "PARTIAL"}}
                    return {**source, "upstream_evidence": evidence}, digest
                def direct_native(*args, **kwargs):
                    entered_direct.append(True)
                    raise ValueError("LEGACY_DIRECT_NATIVE_VERIFIER_ENTERED")
                patch.setattr(owner, "_source", source_with_native_marker)
                patch.setattr(workflow, "verify_native_stage7_minutes", direct_native)
                assert plan_owner.carry_stage7(context).status == "FAILED"
                assert not entered_direct
                assert owner.publications.read(prior.TARGET, "pool", "d1_stage7") is None
                return

            def unavailable(*args, **kwargs):
                raise ValueError("D1_STAGE7_EXACT_A_MINUTE_SOURCE_UNAVAILABLE")
            patch.setattr(owner, "carry_stage7", unavailable)
            result = plan_owner.carry_stage7(context)
            assert result.status == "FAILED"
            assert not entered_legacy
            assert "D1_STAGE7_EXACT_A_MINUTE_SOURCE_UNAVAILABLE" in result.reason
            assert owner.publications.read(prior.TARGET, "pool", "d1_stage7") is None
            return
        owner.carry_stage7(prior.DAY, stage_publication_id=original["publication_id"],
            asof=prior.at("15:02:04"), calendar=calendar)
        published = owner.publications.read(prior.TARGET, "pool", "d1_stage7")
        base = {"trade_date": prior.TARGET, "execution_mode": "NATURAL", "payload": {"pools": {}}}
        lane = stage7_supplement(base, published, cutoff=prior.at("15:02:05"))
        assert lane == published["payload"]["pool"]
        source = lane["source_binding"]
        assert (source["shared_requested_rows"], source["shared_raw_rows"]) == (298, 298)
        assert (source["requested_count"], source["source_count"]) == (9, 9)
        assert source["raw_receipt_sha256"] == "c" * 64 and source["raw_run_id"] == "raw-run"
        assert all(row["stage_selection_eligible"] is False and row["source_merge_role"] == "SOURCE_ONLY"
                   for row in lane["rows"])
        assert stage7_supplement(base, published, cutoff=prior.at("15:02:03")) is None


@pytest.mark.parametrize("scenario", ["complete", "registered_missing", "direct_native_marker"])
def test_stage7_native_consumer_uses_exact_registered_coverage_and_asof(tmp_path, scenario):
    configured = os.environ.get("V4_NATIVE_REPLAY_APP")
    if not configured:
        pytest.skip("requires the sealed native application and its registered Stage7 addon")
    command = [sys.executable, "-B", str(Path(__file__).resolve()), str(tmp_path), scenario]
    env = dict(os.environ, PYTHONPATH=str(Path(configured).resolve(strict=True)), PYTHONDONTWRITEBYTECODE="1")
    run = subprocess.run(command, check=False, capture_output=True, text=True, env=env, timeout=50)
    assert run.returncode == 0, run.stderr


if __name__ == "__main__":
    replay(Path(sys.argv[1]), sys.argv[2])
