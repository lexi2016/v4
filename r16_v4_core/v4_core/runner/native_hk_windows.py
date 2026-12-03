"""Connect the evening HK plan windows to the existing dated ingestion and cache contracts."""
from hashlib import sha256
from time import sleep

from v4_core.composite_manifest import PublicationConflict

from v4_core.contracts.workflows import HK_CLOSE_ROLES, SAFE, SHA256, aware_timestamp
from v4_core.runner.cache_lanes import read_hk_cache, write_hk_cache
from v4_core.runner.evidence import DatedInputs, FileEvidence, iso_date, mapping, require
from v4_core.runner.native_capture import bounded_error_reason
from v4_core.runner.plan import CLAIM_WINDOW, SessionScope
from v4_core.runner.plan_dispatch import SourceDecision, TaskResult
from v4_core.runner.slots import _same_day_hk_rows, run_slot
from v4_core.runner.state import WriterBusy, json_bytes, writer_lease

_INGEST = HK_CLOSE_ROLES["hk_ingest"]
_WRITE = HK_CLOSE_ROLES["hk_cache_write"]
_READ = HK_CLOSE_ROLES["hk_cache_read"]


class _HkInputsPending(LookupError):
    """The independent original owner or exact prior run has not published."""


def _cache_inputs(directory, day, target, source, digest):
    entry = mapping(source.get("hk_cache"), "HK_CACHE_SOURCE_UNAVAILABLE")
    require(iso_date(entry.get("source_date")) == day and iso_date(entry.get("target_date")) == target,
            "HK_CACHE_SOURCE_SESSION_MISMATCH")
    content = mapping(source.get("files"), "HK_CACHE_OWNER_BYTES_UNAVAILABLE")
    files = {}
    for kind in ("artifact", "manifest", "receipt"):
        ref = mapping(entry.get(kind), "HK_CACHE_SOURCE_FILE_UNBOUND")
        name = ref.get("path")
        require(isinstance(name, str) and name and name not in files and isinstance(content.get(name), str),
                "HK_CACHE_SOURCE_FILE_UNBOUND")
        raw = content[name].encode("utf-8")
        expected = ref.get("sha256")
        require(isinstance(expected, str) and SHA256.fullmatch(expected)
                and sha256(raw).hexdigest() == expected, f"HK_CACHE_{kind.upper()}_SHA_MISMATCH")
        files[name] = (FileEvidence(name, expected, raw), None)
    require(set(files) == set(content), "HK_CACHE_OWNER_BYTES_UNEXPECTED")
    return DatedInputs(directory, day, {"hk_cache": entry}, digest, files)


class HkCloseWindows:
    """Admit owner drops and leave immutable outcome receipts for the natural ledger."""

    def __init__(self, config, calendar, clock, ledger, owner_factory, admit, require_scope, find_staged):
        self.config, self.calendar, self.clock, self.ledger = config, calendar, clock, ledger
        self.owner_factory, self.admit = owner_factory, admit
        self.require_scope, self.find_staged = require_scope, find_staged

    def _scope(self, task, day, start, now, mode):
        role = HK_CLOSE_ROLES[task]
        require(mode == "NATURAL" and role == f"hk/{start:%H%M}"
                and start.date().isoformat() == day and start <= now < start + CLAIM_WINDOW,
                "HK_CLOSE_NATURAL_WINDOW_UNBOUND")
        market = "HK" if role == _INGEST else "HK_CONNECT"
        session = self.calendar.session(market, day)
        require(session is not None and session.close_at < start, "HK_CLOSE_MARKET_SESSION_UNBOUND")
        target = day if role == _INGEST else self.calendar.next_session(market, day).date
        self.require_scope(self.config, day, roles=frozenset({role}))
        return role, SessionScope(market, day, target), session.close_at

    def _writer_record(self, owner, day, target):
        if self.ledger is None:
            raise ValueError("HK_CACHE_WRITER_LEDGER_UNBOUND")
        event = self.ledger.read(day)["events"].get("fixed:1730:hk_cache_write")
        if event is None or event["state"] != "DONE" or not event["attempts"]:
            raise _HkInputsPending("HK_CACHE_WRITER_NATURAL_NOT_COMPLETE")
        attempt = event["attempts"][-1]
        refs = attempt["refs"]
        cited = [value.rsplit(":", 1)[1] for value in refs if value.startswith("native:composite:")]
        require(len(cited) == 1 and attempt["status"] == "DONE" and attempt["execution_mode"] == "NATURAL", "HK_CACHE_WRITER_NATURAL_PIN_UNBOUND")
        publications = owner.publications
        snapshot = publications.manifests.resolve(cited[0])
        active = publications.manifests.active()
        record = publications.read_pinned(snapshot, day, "hk", "1730")
        require(record and active and active.references.get(f"{day}/{_WRITE}") == record["publication_id"]
                and f"native:{_WRITE}:{record['publication_id']}" in refs
                and record["run_id"] == attempt["attempt_id"] and record["execution_mode"] == "NATURAL"
                and record["payload"]["source_date"] == day and record["payload"]["target_date"] == target
                and record["payload"]["status"] == "READY"
                and aware_timestamp(event["spec"]["scheduled_for"]) <= aware_timestamp(record["observed_at"])
                <= aware_timestamp(attempt["completed_at"]),
                "HK_CACHE_WRITER_NATURAL_PIN_UNBOUND")
        return record

    def resolve_source(self, task, day, start, now, mode):
        try:
            role, scope, _ = self._scope(task, day, start, now, mode)
            if role == _READ:
                owner = self.owner_factory(self.config)
                self._writer_record(owner, day, scope.observation_date)
            elif not self.find_staged(self.config, start, roles=frozenset({role})):
                raise _HkInputsPending("HK_EXACT_OWNER_DROP_UNAVAILABLE")
        except _HkInputsPending as exc:
            return SourceDecision("WAITING_INPUT", str(exc), (scope,))
        except (OSError, TypeError, ValueError, KeyError) as exc:
            return SourceDecision("BLOCKED", bounded_error_reason(exc))
        return SourceDecision("READY", "HK_EXACT_WINDOW_INPUT_BOUND", (scope,))

    def _admitted_drop(self, owner, start, now, role, close_at):
        roles = frozenset({role})
        staged = self.find_staged(self.config, start, roles=roles)
        require(staged is not None, "HK_EXACT_OWNER_DROP_UNAVAILABLE")
        receipt = self.admit(self.config, start, now, staged_pin=staged, requested_roles=roles)
        evidence = receipt.get("sources", {}).get(role) if receipt.get("new_capture_verified") is True else None
        require(evidence, receipt.get("reason", "HK_EXACT_OWNER_DROP_UNBOUND"))
        day = start.date().isoformat()
        binding = owner._manifest(day)[role]
        source, digest = owner._source(day, role, binding, now)
        require(digest == evidence["sha256"] and close_at <= aware_timestamp(source["source_timestamp"]) <= now,
                "HK_EXACT_CLOSE_SOURCE_PIN_MISMATCH")
        return source, digest, staged, evidence["capture_owner"]

    def execute(self, context):
        cfg = self.config
        day, start, now = context.execution_date, context.scheduled_for, self.clock()
        try:
            role, scope, close_at = self._scope(context.task, day, start, now, context.execution_mode)
            require(context.session_scopes == (scope,), "HK_CLOSE_LEDGER_SCOPE_UNBOUND")
            owner = self.owner_factory(cfg)
            target = scope.observation_date
            if role == _READ:
                prior = self._writer_record(owner, day, target)
                source, digest, staged, capture_owner = prior["payload"], prior["input_sha256"], None, None
            else:
                source, digest, staged, capture_owner = self._admitted_drop(owner, start, now, role, close_at)
            with writer_lease(cfg.data_dir, cfg.logs_dir, f"{day}/{role}") as lease:
                payload = {"source_date": day, "target_date": target, "market": scope.market, **SAFE}
                if role == _INGEST:
                    raw_rows = source.get("bars")
                    rows = _same_day_hk_rows(raw_rows, day)
                    require(rows and len(rows) == len(raw_rows), "HK_EXACT_CLOSE_ROWS_INVALID")
                    result = run_slot(cfg, day, "slot_5_hk_and_evening", phase="hk_ingest",
                                      hk_bars_data=json_bytes(rows), lease=lease)
                    require(result["status"] in {"DONE", "PARTIAL"},
                            result.get("reason", "HK_CLOSE_INGEST_UNAVAILABLE"))
                    status = "READY" if result["status"] == "DONE" else "PARTIAL"
                    payload.update(result, status=status)
                elif role == _WRITE:
                    inputs = _cache_inputs(cfg.data_dir, day, target, source, digest)
                    result = write_hk_cache(cfg.data_dir, inputs, asof=aware_timestamp(source["observed_at"]))
                    payload.update(result, cache_source=inputs.entry("hk_cache"))
                else:
                    # Recheck after entering the global writer lease before reading the cache bytes.
                    require(self._writer_record(owner, day, target)["publication_id"] == prior["publication_id"],
                            "HK_CACHE_WRITER_NATURAL_PIN_CHANGED")
                    result, _ = read_hk_cache(cfg.data_dir, day, target, expected_entry=source["cache_source"], asof=now)
                    require(result["cache_sha256"] == source["cache_sha256"], "HK_CACHE_WRITER_OUTPUT_SHA_MISMATCH")
                    payload.update(result, writer_publication_id=prior["publication_id"])
                if staged:
                    payload.update(staging_sha256=staged, capture_owner=capture_owner)
                refs = self._publish(owner, day, role, payload, digest, context.attempt_id)
            return TaskResult("DONE" if payload["status"] == "READY" else "PARTIAL", refs)
        except (LookupError, OSError, TypeError, ValueError, KeyError, WriterBusy) as exc:
            return TaskResult("FAILED", reason=bounded_error_reason(exc))

    def _publish(self, owner, day, role, payload, digest, attempt_id):
        observed = self.clock().isoformat()
        for delay in (0.05, 0.10, None):
            try:
                with owner.publications.transaction() as commit:
                    record = owner.publications.publish(day, "hk", role.split("/")[1], payload,
                        mode="NATURAL", input_sha256=digest, observed_at=observed, run_id=attempt_id)
                    require(record["run_id"] == attempt_id, "HK_WINDOW_PUBLICATION_ATTEMPT_UNBOUND")
                require(commit.publication_id, "HK_WINDOW_COMPOSITE_PIN_UNBOUND")
                return f"native:{role}:{record['publication_id']}", f"native:composite:{commit.publication_id}"
            except (PublicationConflict, WriterBusy):
                if delay is None:
                    raise
                # 18:00 runs alongside research. Retry the manifest CAS only;
                # the ingestion or cache work above must not run twice.
                sleep(delay)
