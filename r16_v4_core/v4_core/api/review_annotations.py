"""Exact-source text edits for isolated A-share review readback."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from v4_core.contracts.workflows import SHA256, safe_record
from v4_core.read_models.workflows import match_trade_date
from v4_core.runner.state import WriterBusy, json_bytes, publish_json, writer_lease


_SECTIONS = {
    "prior_plan_rows": (("mapped_theme", "planned_anchor"), "tomorrow_scenario"),
    "board_rows": (("id",), "next_trigger"),
    "intraday_handoff_rows": (("theme",), "afternoon_handoff"),
}
_EDIT_SCOPE = "SCRATCH_A_REVIEW_TEXT_EDIT"
_FILE_LIMIT = 128 * 1024


class ReviewTextEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    archive_sha256: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    close_publication_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    expected_revision: Annotated[str, StringConstraints(max_length=40)] | None
    value: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]


def _editable_rows(review):
    entries = {}
    for section, (identity, field) in _SECTIONS.items():
        rows = review.get(section)
        if not isinstance(rows, list) or len(rows) > 100:
            continue
        unique = {}
        for position, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            values = [row.get(key) for key in identity]
            value = row.get(field)
            if not all(isinstance(item, str) and item for item in values) or not isinstance(value, str):
                continue
            key = sha256(json_bytes([section, *values])).hexdigest()
            if key in unique:
                raise HTTPException(409, "A_REVIEW_EDIT_AMBIGUOUS_ARCHIVE_ROW")
            unique[key] = {"section": section, "row_index": position, "field": field, "original": value}
        entries.update(unique)
    return entries


def build_review_annotations_router(native):
    router = APIRouter(prefix="/api/v4/review/scratch-edits", tags=["a-review-scratch-edits"])
    root = native.root / "a_review_scratch_edits"

    def archive(date, publication_id):
        if not SHA256.fullmatch(publication_id):
            raise HTTPException(422, "A_REVIEW_EDIT_EXACT_COMPOSITE_REQUIRED")
        try:
            day = match_trade_date(date)
            snapshot = native.manifests.resolve(publication_id)
            record = native.read_pinned(snapshot, day, "review", "close")
        except (OSError, ValueError) as exc:
            raise HTTPException(404, "A_REVIEW_EDIT_ARCHIVE_UNAVAILABLE") from exc
        payload = record.get("payload") if record else None
        markets = payload.get("market_reviews") if isinstance(payload, dict) else None
        review = markets.get("A") if isinstance(markets, dict) else None
        if not isinstance(review, dict) or not safe_record(payload):
            raise HTTPException(404, "A_REVIEW_EDIT_ARCHIVE_UNAVAILABLE")
        entries = _editable_rows(review)
        if not entries:
            raise HTTPException(404, "A_REVIEW_EDIT_ARCHIVE_UNAVAILABLE")
        digest = sha256(json_bytes(record)).hexdigest()
        path = root / f"{digest}.json"
        if root.resolve() != root or path.resolve() != path or (root / ".r16-writer.lock").is_symlink():
            raise HTTPException(409, "A_REVIEW_EDIT_PATH_UNBOUND")
        binding = {"date": day, "publication_id": publication_id, "close_publication_id": record["publication_id"],
                   "archive_sha256": digest}
        return path, binding, entries

    def read(path, digest, entries):
        try:
            with path.open("rb") as stream:
                raw = stream.read(_FILE_LIMIT + 1)
            if len(raw) > _FILE_LIMIT:
                raise ValueError("scratch edits exceed bound")
            value = json.loads(raw)
            edits = value["edits"]
            if not isinstance(edits, dict) or digest != value["archive_sha256"] or edits.keys() - entries.keys():
                raise ValueError("scratch edits scope mismatch")
            for edit in edits.values():
                if (not isinstance(edit, dict) or set(edit) != {"value", "revision"}
                        or not isinstance(edit["value"], str) or not 1 <= len(edit["value"]) <= 400
                        or datetime.fromisoformat(edit["revision"]).utcoffset() != timezone.utc.utcoffset(None)):
                    raise ValueError("invalid scratch edit")
            return edits
        except FileNotFoundError:
            return {}
        except (OSError, TypeError, ValueError, KeyError) as exc:
            raise HTTPException(409, "A_REVIEW_EDIT_INTEGRITY_FAILURE") from exc

    def response(binding, entries, edits):
        return {**binding, "scope": _EDIT_SCOPE, "RESEARCH_ONLY": True,
                "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
                "entries": {key: {**entry, **edits.get(key, {"value": entry["original"], "revision": None})}
                            for key, entry in entries.items()}}

    @router.get("")
    def get_scratch_review(date: str, publication_id: str):
        path, binding, entries = archive(date, publication_id)
        return response(binding, entries, read(path, binding["archive_sha256"], entries))

    @router.put("/{key}")
    def save_scratch_review(key: str, edit: ReviewTextEdit, request: Request, date: str, publication_id: str):
        if request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}":
            raise HTTPException(403, "A_REVIEW_EDIT_SAME_ORIGIN_REQUIRED")
        path, binding, entries = archive(date, publication_id)
        digest = binding["archive_sha256"]
        if edit.archive_sha256 != digest or edit.close_publication_id != binding["close_publication_id"]:
            raise HTTPException(409, "A_REVIEW_EDIT_ARCHIVE_CHANGED")
        if key not in entries:
            raise HTTPException(404, "A_REVIEW_EDIT_ROW_UNAVAILABLE")
        try:
            with writer_lease(root, root, "a-review-scratch-edits") as lease:
                edits = read(path, digest, entries)
                current = edits.get(key, {"value": entries[key]["original"], "revision": None})
                if edit.value != current["value"]:
                    if edit.expected_revision != current["revision"]:
                        raise HTTPException(409, "A_REVIEW_EDIT_REVISION_CHANGED")
                    edits[key] = {"value": edit.value, "revision": datetime.now(timezone.utc).isoformat()}
                    body = {"archive_sha256": digest, "edits": edits}
                    if len(json_bytes(body)) > _FILE_LIMIT:
                        raise HTTPException(409, "A_REVIEW_EDIT_STORAGE_LIMIT")
                    publish_json(path, body, lease=lease)
        except WriterBusy as exc:
            raise HTTPException(409, "A_REVIEW_EDIT_BUSY") from exc
        return response(binding, entries, edits)

    return router
