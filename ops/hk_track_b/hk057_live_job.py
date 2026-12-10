"""HK-only 08:39 research watchlist job. Use its calendar-only dry run for canaries."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import date, datetime, time
import fcntl
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from hk_premarket_independent_merger import (
    HK_FOLDER, HK_TZ, LOCKS, EvidenceError, iso_date, load_lockup_sources, merge, official_items,
    output_bytes, require, sfc_blacklist, source_bytes, source_seal,
)


START_DATE = date(2026, 12, 11)
BUNDLE = Path(__file__).resolve().parent
HELPER = "hk057_official_evidence.py"
FILE_LIMIT = 8_500_000
FILE_FIELDS = "id,name,parents,sha256Checksum,size,webViewLink,createdTime,modifiedTime"
DRIVE_ID = re.compile(r"[A-Za-z0-9_-]{10,}\Z")


def emit(value, path=None):
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if path is not None:
        output_bytes(path, serialized.encode("utf-8"))
    stream = sys.stderr if value.get("status") == "FAILED" else sys.stdout
    print(json.dumps(value, ensure_ascii=False, sort_keys=True), file=stream)


def calendar_gate(payload, target):
    start = iso_date(payload["covered_from"])
    end = iso_date(payload["covered_through"])
    require(bool(payload["source_ref"]) and start <= end, "invalid calendar provenance")
    sessions = [iso_date(value) for value in payload["session_dates"]]
    require(sessions and sessions == sorted(set(sessions))
            and start <= sessions[0] <= sessions[-1] <= end
            and all(session.weekday() < 5 for session in sessions), "invalid session set")
    if target < START_DATE:
        return "NOOP_BEFORE_EFFECTIVE_DATE", None
    require(start <= target <= end, "target beyond verified HK calendar horizon")
    if target not in sessions:
        return "NOOP_NON_HK_TRADING_DAY", None
    previous = [session for session in sessions if session < target]
    require(previous, "prior HK trading day unavailable")
    return "HK_TRADING_DAY", previous[-1]


class GoogleDrive:
    def __init__(self, executable):
        self.executable = Path(executable)
        require(self.executable.is_absolute() and self.executable.is_file(), "invalid GWS executable")

    def command(self, operation, params, *args, timeout=45):
        result = subprocess.run(
            [str(self.executable), "drive", "files", operation, "--params", json.dumps(params), *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False,
        )
        require(result.returncode == 0, f"GWS Drive {operation} failed with exit {result.returncode}")
        return result.stdout

    def matching(self, name):
        require(re.fullmatch(r"[A-Z0-9_]+\.(?:csv|txt|json)", name) is not None, "invalid HK-only filename")
        query = f"'{HK_FOLDER}' in parents and trashed=false and name='{name}'"
        payload = json.loads(self.command("list", {
            "q": query, "fields": f"files({FILE_FIELDS}),nextPageToken", "pageSize": 20,
            "supportsAllDrives": True, "includeItemsFromAllDrives": True,
        }))
        require(not payload.get("nextPageToken"), f"ambiguous Drive results for {name}")
        files = payload["files"]
        for item in files:
            self.validate(item, name)
        return files

    @staticmethod
    def validate(item, name):
        require(item.get("name") == name and item.get("parents") == [HK_FOLDER]
                and DRIVE_ID.fullmatch(item.get("id", "")) is not None,
                "unexpected Drive response identity or parent")

    def download(self, item, target):
        self.validate(item, target.name)
        declared_size = int(item["size"])
        require(0 <= declared_size <= FILE_LIMIT, "remote HK input size exceeds budget")
        with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
            download_path = Path(scratch) / target.name
            self.command("get", {"fileId": item["id"], "alt": "media", "supportsAllDrives": True},
                         "-o", str(download_path))
            require(download_path.stat().st_size == declared_size, "download disagrees with Drive byte count")
            blob = download_path.read_bytes()
            if item.get("sha256Checksum"):
                require(item["sha256Checksum"] == source_seal(blob)["sha256"], "remote SHA-256 mismatch")
            output_bytes(target, blob)

    def publish(self, outputs):
        pending = []
        result = {}
        for path in outputs:
            seal = source_seal(path.read_bytes())
            minimum = 0 if path.name.endswith("_FUTU.txt") else 1
            require(minimum <= seal["bytes"] <= FILE_LIMIT, f"invalid output size for {path.name}")
            files = self.matching(path.name)
            require(len(files) <= 1, f"duplicate destination objects for {path.name}")
            if files:
                remote = files[0]
                require(str(remote.get("size")) == str(seal["bytes"])
                        and remote.get("sha256Checksum") == seal["sha256"],
                        f"destination already contains different or unverifiable bytes for {path.name}")
                result[path.name] = self.acknowledgment("REUSED_IDENTICAL", remote, seal)
            else:
                pending.append((path, seal))

        for path, seal in pending:
            mime = {".csv": "text/csv", ".txt": "text/plain", ".json": "application/json"}[path.suffix]
            remote = json.loads(self.command(
                "create", {"supportsAllDrives": True, "fields": FILE_FIELDS},
                "--json", json.dumps({"name": path.name, "parents": [HK_FOLDER]}),
                "--upload", str(path), "--upload-content-type", mime, timeout=90,
            ))
            self.validate(remote, path.name)
            if remote.get("sha256Checksum"):
                require(remote["sha256Checksum"] == seal["sha256"], "upload acknowledged different bytes")
            if "size" in remote:
                require(int(remote["size"]) == seal["bytes"], "upload acknowledged different size")
            result[path.name] = self.acknowledgment("CREATED", remote, seal)
        return result

    @staticmethod
    def acknowledgment(disposition, remote, seal):
        file_id = remote["id"]
        return {"disposition": disposition, "id": file_id,
                "url": f"https://drive.google.com/open?id={file_id}", **seal}


def available_at(item, cutoff):
    event_times = [datetime.fromisoformat(item[key]) for key in ("modifiedTime", "createdTime") if item.get(key)]
    require(event_times and all(value.utcoffset() is not None for value in event_times),
            "missing or invalid Drive availability timestamp")
    return max(event_times) <= cutoff


def upstream_names(target):
    compact = target.strftime("%Y%m%d")
    return (f"LINE_HK_PREMARKET_{compact}.csv", f"LINE_HK_CATALYST_PREMARKET_{compact}.csv",
            f"HK_SWEEP_{compact}.csv")


def stage_upstreams(drive, root, local, target, cutoff):
    names = upstream_names(target)
    result = {}
    for name in names:
        destination = root / name
        local_file = local / name if local is not None else None
        if local_file is not None and (local_file.exists() or local_file.is_symlink()):
            require(local_file.is_file() and not local_file.is_symlink(), "unsafe local HK upstream file")
            stat = local_file.stat()
            require(0 <= stat.st_size <= FILE_LIMIT, "local HK upstream exceeds byte budget")
            if datetime.fromtimestamp(stat.st_mtime, HK_TZ) <= cutoff:
                blob = local_file.read_bytes()
                after = local_file.stat()
                require((stat.st_ino, stat.st_size, stat.st_mtime_ns)
                        == (after.st_ino, after.st_size, after.st_mtime_ns), "unstable local HK upstream")
                output_bytes(destination, blob)
                result[name] = {"source": "LOCAL_HK_OUTBOX", **source_seal(blob)}
                continue
        matches = [item for item in drive.matching(name) if available_at(item, cutoff)]
        require(len(matches) <= 1, f"conflicting scoped upstream objects for {name}")
        if matches:
            item, = matches
            drive.download(item, destination)
            result[name] = {"source": "HK_DRIVE_FOLDER", "id": item["id"],
                            **source_seal(destination.read_bytes())}
        else:
            require(not destination.exists(), "recorded staged input disagrees with current source visibility")
            result[name] = {"source": "MISSING_AT_0839"}
    require(result[names[0]]["source"] != "MISSING_AT_0839", "mandatory same-day HK032 upstream unavailable")
    return result


def manifest_bytes(payload):
    return (json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def load_commit(folder, header):
    require(folder.is_dir() and not folder.is_symlink(), f"missing or invalid {folder.name} commit directory")
    raw = source_bytes(folder / "commit.json")
    record = json.loads(raw)
    require(all(record.get(key) == value for key, value in header.items()),
            f"{folder.name} commit does not match this frozen session")
    return record["files"], source_seal(raw)["sha256"]


def freeze_inputs(root, drive, local, target, cutoff, recovery_only):
    folder = root / "inputs"
    header = {"format": "HK057_STAGED_INPUTS_V1", "trade_date": target.isoformat(), "cutoff": cutoff.isoformat()}
    if not (folder.exists() or folder.is_symlink()):
        require(not recovery_only, "no premarket input snapshot to recover")
        attempt = Path(tempfile.mkdtemp(prefix=".inputs-attempt-", dir=root))
        files = stage_upstreams(drive, attempt, local, target, cutoff)
        output_bytes(attempt / "commit.json", manifest_bytes({**header, "files": files}))
        attempt.rename(folder)
    files, snapshot_hash = load_commit(folder, header)
    names = upstream_names(target)
    require(set(files) == set(names), "incomplete upstream commit")
    require(files[names[0]]["source"] != "MISSING_AT_0839", "committed HK032 upstream missing")
    for name, seal in files.items():
        path = folder / name
        if seal["source"] == "MISSING_AT_0839":
            require(not (path.exists() or path.is_symlink()), "missing-input commitment contradicted by a staged file")
        else:
            require(source_seal(source_bytes(path)) == {key: seal[key] for key in ("bytes", "sha256")},
                    f"staged input SHA-256 mismatch for {name}")
    return folder, files, snapshot_hash


def acquire_official(inputs, attempt, target, prior, cutoff):
    official_helper = BUNDLE / HELPER
    require(official_helper.is_file(), "official HK evidence helper unavailable")
    acquisition = subprocess.run([
        sys.executable, str(official_helper), "--trade-date", target.isoformat(),
        "--cutoff", cutoff.isoformat(), "--prior-session", prior.isoformat(),
        "--input-dir", str(inputs), "--out-dir", str(attempt),
    ], check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    require(acquisition.returncode == 0,
            f"official source helper exit {acquisition.returncode}; retained {attempt.name}")


def freeze_evidence(root, inputs, input_commit_sha256, target, prior, cutoff, recovery_only):
    folder = root / "evidence"
    header = {
        "format": "HK057_OFFICIAL_EVIDENCE_V1", "trade_date": target.isoformat(),
        "cutoff": cutoff.isoformat(), "prior_session": prior.isoformat(), "input_commit_sha256": input_commit_sha256,
    }
    names = ("official.json", "sfc.json")
    if not (folder.exists() or folder.is_symlink()):
        require(not recovery_only, "no complete premarket official/SFC evidence pair to recover")
        attempt = Path(tempfile.mkdtemp(prefix=".evidence-attempt-", dir=root))
        acquire_official(inputs, attempt, target, prior, cutoff)
        official, sfc = (source_bytes(attempt / name) for name in names)
        _, provenance = official_items(official, target)
        require(iso_date(provenance["source_as_of_date"]) in {prior, target},
                "official evidence predates prior HK session")
        sfc_blacklist(sfc, target)
        files = {name: source_seal(blob) for name, blob in zip(names, (official, sfc), strict=True)}
        output_bytes(attempt / "commit.json", manifest_bytes({**header, "files": files}))
        attempt.rename(folder)
    files, snapshot_hash = load_commit(folder, header)
    require(set(files) == set(names), "incomplete official/SFC evidence commitment")
    for name, seal in files.items():
        require(source_seal(source_bytes(folder / name)) == seal, f"official evidence SHA-256 mismatch for {name}")
    return folder, snapshot_hash


def freeze_lockup(root, source_config, evidence, input_hash, evidence_hash, target, cutoff, recovery_only):
    """Commit only target-candidate IPO rows beside the existing frozen session proofs."""
    folder = root / "ipo_lockup"
    header = {
        "format": "HK059_CANDIDATE_IPO_LOCKUP_V1", "trade_date": target.isoformat(),
        "cutoff": cutoff.isoformat(), "input_commit_sha256": input_hash, "official_commit_sha256": evidence_hash,
    }
    name = "candidate_ipo_dates.json"
    if not (folder.exists() or folder.is_symlink()):
        require(not recovery_only, "no premarket IPO metadata snapshot to recover")
        attempt = Path(tempfile.mkdtemp(prefix=".ipo-lockup-attempt-", dir=root))
        official, _ = official_items(source_bytes(evidence / "official.json"), target)
        lookup, provenance = load_lockup_sources(source_config, target, set(official))
        projection = manifest_bytes({"candidate_listing_dates": lookup, "source_provenance": provenance})
        output_bytes(attempt / name, projection)
        output_bytes(attempt / "commit.json", manifest_bytes({**header, "files": {name: source_seal(projection)}}))
        attempt.rename(folder)
    files, snapshot_hash = load_commit(folder, header)
    require(set(files) == {name}, "incomplete IPO metadata commitment")
    raw = source_bytes(folder / name)
    require(source_seal(raw) == files[name], "IPO metadata snapshot SHA-256 mismatch")
    projection = json.loads(raw)
    return (projection["candidate_listing_dates"], projection["source_provenance"]), snapshot_hash


@contextmanager
def exclusive_date_lock(path):
    with path.open("a+b") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise EvidenceError("another HK session job already holds the lock") from exc
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def execute(config, now, target, dry_run=False):
    state = Path(config["state_root"])
    require(state.is_absolute(), "HK state root must be absolute")
    key = target.strftime("%Y%m%d")
    root = state / f"_live_premarket_{target.year}" / key
    report = {**LOCKS, "trade_date": target.isoformat(), "destination_folder_id": HK_FOLDER,
              "started_at": now.isoformat(), "dry_run": dry_run}
    calendar_path = Path(config["calendar_file"])
    calendar_blob = calendar_path.read_bytes()
    calendar = json.loads(calendar_blob)
    decision, prior = calendar_gate(calendar, target)
    report.update(status=decision, calendar_source=calendar["source_ref"],
                  calendar_file=source_seal(calendar_blob), prior_session=prior.isoformat() if prior else None)
    lockup_config = Path(config["lockup_source_config"])
    require(lockup_config.is_absolute(), "HK IPO metadata config path must be absolute")
    if dry_run:
        _, report["lockup_source_health"] = load_lockup_sources(lockup_config, target, set())
        emit(report)
        return 0

    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    process_report = root / "job_receipt.json"
    if decision != "HK_TRADING_DAY":
        emit(report, process_report)
        return 0
    cutoff = datetime.combine(target, time(8, 39), HK_TZ)
    intake = now.date() == target and (now.hour, now.minute) == (8, 39)
    recovery_only = not intake and cutoff < now < datetime.combine(target, time(9), HK_TZ) and all(
        (root / subdir / "commit.json").is_file() for subdir in ("inputs", "evidence", "ipo_lockup")
    )
    if not (intake or recovery_only):
        report["status"] = "NOOP_MISSED_0839_WINDOW"
        emit(report, None if process_report.exists() else process_report)
        return 0
    report["recovery_only"] = recovery_only

    stage = "lock"
    previous = {}
    try:
        with exclusive_date_lock(root / ".job.lock"):
            if process_report.exists():
                previous = json.loads(source_bytes(process_report))
            drive = GoogleDrive(config["gws_executable"])
            local = Path(config["local_upstream_dir"]) if config.get("local_upstream_dir") else None
            if local is not None:
                require(local.is_absolute(), "local HK outbox must be an absolute path")
            stage = "upstream"
            inputs, report["upstreams"], input_hash = freeze_inputs(root, drive, local, target, cutoff, recovery_only)
            stage = "official_proof"
            evidence, evidence_hash = freeze_evidence(root, inputs, input_hash, target, prior, cutoff, recovery_only)
            stage = "ipo_lockup"
            lockup_snapshot, lockup_hash = freeze_lockup(
                root, lockup_config, evidence, input_hash, evidence_hash, target, cutoff, recovery_only,
            )
            report["frozen_snapshot_sha256"] = {
                "inputs": input_hash, "official_and_sfc": evidence_hash, "ipo_lockup": lockup_hash,
            }
            stage = "merge"
            outputs = root / "outputs"
            receipt = merge(target, inputs, evidence / "official.json", evidence / "sfc.json", outputs,
                            lockup_snapshot=lockup_snapshot)
            require(receipt["ashare_hub_uploads_count"] == 0
                    and receipt["ashare_cross_join_count"] == 0, "A-share isolation mismatch")
            stage = "publish"
            stem = f"HK_PREMARKET_MERGED_{key}"
            paths = [outputs / name for name in (
                f"{stem}.csv", f"{stem}_FUTU.txt", f"{stem}_SHA256_RECEIPT.json")]
            if previous.get("status") == "COMPLETE":
                require(previous["frozen_snapshot_sha256"] == report["frozen_snapshot_sha256"],
                        "completed upload belongs to a different frozen snapshot")
                require(set(previous["delivery"]) == {path.name for path in paths},
                        "incomplete recorded successful delivery")
                for path in paths:
                    ack = previous["delivery"][path.name]
                    require(source_seal(source_bytes(path)) == {key: ack[key] for key in ("bytes", "sha256")},
                            f"rerendered output differs from acknowledged upload for {path.name}")
                emit({**previous, "rerun_status": "REUSED_LOCAL_SUCCESS_RECEIPT"})
                return 0
            report["delivery"] = drive.publish(paths)
            report.update(status="COMPLETE", upstream_status=receipt["upstream_status"],
                          ranked_codes=receipt["ranked_codes"], tier1_codes=receipt["tier1_codes"],
                          futu_codes=receipt["futu_codes"], lockup_demoted_codes=receipt["lockup_demoted_codes"],
                          lockup_data_gap_count=receipt["lockup_data_gap_count"])
            emit(report, process_report)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        report.update(status="FAILED", stage=stage, error=str(exc))
        preserve_receipt = stage == "lock" or previous.get("status") == "COMPLETE"
        emit(report, None if preserve_receipt else process_report)
        return 2
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--trade-date", help="Only available for the no-network calendar dry run.")
    args = parser.parse_args()
    if args.trade_date and not args.dry_run:
        parser.error("--trade-date requires --dry-run")
    try:
        now = datetime.now(HK_TZ)
        target = iso_date(args.trade_date) if args.trade_date else now.date()
        config = json.loads(args.config.read_bytes())
        return execute(config, now, target, args.dry_run)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        emit({**LOCKS, "status": "FAILED", "stage": "configuration_or_calendar", "error": str(exc)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
