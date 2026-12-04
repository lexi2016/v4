"""Store research-only markers for the pinned manager archive in scratch mode."""
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from v4_core.api import manager_saved
from v4_core.runner.state import WriterBusy, publish_json, writer_lease


class ManagerAnnotation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["UNREVIEWED", "REVIEWED", "FLAGGED"]


def build_manager_annotations_router(data_dir: Path, *, enabled: bool = False) -> APIRouter:
    router = APIRouter(prefix="/api/v4/manager/saved/annotations", tags=["manager-scratch-annotations"])
    if not enabled:
        return router

    archive_sha = manager_saved.SAVED_SHA
    root = data_dir / "manager_annotations"
    path = root / f"{archive_sha}.json"

    def checked_archive(date, phase, run_id, publication_id):
        archived = manager_saved.open_archived_manager(data_dir, date, phase, run_id, publication_id)
        if archived is None:
            raise HTTPException(404, "HISTORICAL_MANAGER_RUN_UNAVAILABLE")
        if (data_dir.resolve() != data_dir or root.resolve() != root or path.resolve() != path
                or (root / ".r16-writer.lock").is_symlink()):
            raise HTTPException(409, "MANAGER_SCRATCH_ANNOTATION_PATH_UNBOUND")
        return {row["symbol"] for row in archived["stocks"]}

    def read(symbols):
        try:
            with path.open("rb") as stream:
                raw = stream.read(128 * 1024 + 1)
            if len(raw) > 128 * 1024:
                raise ValueError("annotation file exceeds bound")
            value = json.loads(raw)
            rows = value["annotations"]
            if not isinstance(rows, dict) or value["archive_sha256"] != archive_sha or rows.keys() - symbols:
                raise ValueError("annotation scope mismatch")
            for row in rows.values():
                if not isinstance(row, dict) or set(row) != {"observed_at", "status"}:
                    raise ValueError("annotation fields are unbound")
                if datetime.fromisoformat(row["observed_at"]).utcoffset() is None:
                    raise ValueError("annotation time is unbound")
                ManagerAnnotation(status=row["status"])
            return rows
        except FileNotFoundError:
            return {}
        except (OSError, TypeError, ValueError, KeyError) as exc:
            raise HTTPException(409, "MANAGER_SCRATCH_ANNOTATION_INTEGRITY_FAILURE") from exc

    def response(rows):
        return {"archive_sha256": archive_sha, "annotations": rows,
                "scope": "SCRATCH_RESEARCH_ANNOTATION", "RESEARCH_ONLY": True,
                "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}

    @router.get("")
    def get_annotations(date: str, phase: str, run_id: str, publication_id: str):
        symbols = checked_archive(date, phase, run_id, publication_id)
        return response(read(symbols))

    @router.put("/{symbol}")
    def set_annotation(symbol: str, annotation: ManagerAnnotation, request: Request,
                       date: str, phase: str, run_id: str, publication_id: str):
        origin = f"{request.url.scheme}://{request.url.netloc}"
        if request.headers.get("origin") != origin:
            raise HTTPException(403, "MANAGER_SCRATCH_SAME_ORIGIN_REQUIRED")
        symbols = checked_archive(date, phase, run_id, publication_id)
        if symbol not in symbols:
            raise HTTPException(404, "MANAGER_SCRATCH_SYMBOL_OUTSIDE_ARCHIVE")
        try:
            with writer_lease(root, root, "manager-scratch-annotations") as lease:
                rows = read(symbols)
                if rows.get(symbol, {}).get("status") != annotation.status:
                    rows[symbol] = {"status": annotation.status, "observed_at": datetime.now(timezone.utc).isoformat()}
                    publish_json(path, {"archive_sha256": archive_sha, "annotations": rows}, lease=lease)
        except WriterBusy as exc:
            raise HTTPException(409, "MANAGER_SCRATCH_ANNOTATION_BUSY") from exc
        return response(rows)

    return router
