"""Read the sealed frozen catalogue or project the isolated same-issuer ledger."""

from hashlib import file_digest
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryFile
from threading import Lock

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from v4_core.api.workflows import manager_envelope
from v4_core.contracts.workbench import CONTEXT_SLOT, KIND
from v4_core.contracts.workflows import SAFE
from v4_core.decoupled.us_mapping_catalog import (
    BASE_FILE_SHA256, CATALOG_BASE, CATALOG_REVIEW, OVERLAY_FILE_SHA256,
    RECOVERY_OVERLAY_NAME, RECOVERY_OVERLAY_SHA256,
)


_ISSUER_SCHEMA = "v4.native_workbench_us_issuer_observations.v1"
_USE = "PENDING_REVIEW"
_SAFETY = {**SAFE, "RESEARCH_ONLY": True, "prediction_validation": "UNTESTED",
           "historical_PIT": "NOT_VALIDATED"}
_FROZEN_FILES = {
    CATALOG_BASE: BASE_FILE_SHA256,
    CATALOG_REVIEW: OVERLAY_FILE_SHA256,
    RECOVERY_OVERLAY_NAME: RECOVERY_OVERLAY_SHA256,
}
_CATALOG_READER = Lock()
_MAX_CATALOG_RESPONSE = 8 * 1024**2
_CORE_ROOT = Path(__file__).resolve().parents[2]
_WORKER_ENTRY = """
import sys
def deny_network(event, args):
    if event.startswith(("socket.", "urllib.", "subprocess.", "os.exec", "os.spawn")):
        raise PermissionError("FROZEN_MAPPING_CATALOG_OUTBOUND_DENIED")
sys.addaudithook(deny_network)
sys.path.insert(0, sys.argv.pop(1))
from v4_core.api.mapping_catalog import _serve_frozen_catalog
_serve_frozen_catalog()
"""


class FrozenMappingCatalog:
    """The read-only release binds the exact original catalogue and both overlays."""

    def __init__(self, binding):
        if (not isinstance(binding, dict) or set(binding) != {"root", "files"}
                or binding["files"] != _FROZEN_FILES or not isinstance(binding["root"], str)):
            raise ValueError("FROZEN_MAPPING_CATALOG_BINDING_INVALID")
        self.root = Path(binding["root"])
        self._check_paths()
        for name, expected in _FROZEN_FILES.items():
            with (self.root / name).open("rb") as member:
                if file_digest(member, "sha256").hexdigest() != expected:
                    raise ValueError("FROZEN_MAPPING_CATALOG_MEMBER_SHA_MISMATCH")

    def _check_paths(self):
        if not self.root.is_absolute() or self.root.resolve(strict=True) != self.root:
            raise ValueError("FROZEN_MAPPING_CATALOG_ROOT_INVALID")
        for name in _FROZEN_FILES:
            path = self.root / name
            if path.resolve(strict=True) != path or not path.is_file():
                raise ValueError("FROZEN_MAPPING_CATALOG_MEMBER_INVALID")

    def read(self, query, research_use, offset, limit, *, snapshot=None):
        # The original overlays contain full audit documents. Keep them out of
        # the long-lived web worker and return only the requested page projection.
        parameters = json.dumps({
            "query": query, "research_use": research_use, "offset": offset, "limit": limit,
            "publication_id": snapshot.publication_id if snapshot else None,
        })
        if not _CATALOG_READER.acquire(timeout=8):
            raise HTTPException(503, "US_HK_MAPPING_CATALOG_BUSY")
        output = None
        try:
            self._check_paths()
            output = TemporaryFile()
            subprocess.run(
                [sys.executable, "-IB", "-c", _WORKER_ENTRY, str(_CORE_ROOT), str(self.root), parameters],
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL, env={}, check=True, timeout=8,
            )
            size = output.tell()
            if not 0 < size <= _MAX_CATALOG_RESPONSE:
                raise ValueError("FROZEN_MAPPING_CATALOG_RESPONSE_SIZE_INVALID")
            output.seek(0)
            return StreamingResponse(iter(lambda stream=output: stream.read(64 * 1024), b""),
                                     media_type="application/json", headers={"Content-Length": str(size)},
                                     background=BackgroundTask(output.close))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            if output is not None:
                output.close()
            raise HTTPException(503, "US_HK_MAPPING_CATALOG_INVALID") from exc
        finally:
            _CATALOG_READER.release()


def _serve_frozen_catalog():
    from v4_core.decoupled.us_mapping_catalog import CatalogStore

    root, parameters = Path(sys.argv[1]), json.loads(sys.argv[2])
    publication_id = parameters.pop("publication_id")
    data = CatalogStore().search(root / CATALOG_BASE, root / CATALOG_REVIEW, **parameters)
    data["source"] = {
        **data["source"], "source_scope": "FROZEN_667_STOCK_MEMBERSHIP",
        "is_membership_snapshot": True, "frozen_member_sha256": dict(_FROZEN_FILES),
    }
    value = manager_envelope({
        "status": "STRUCTURE_VALID",
        **({"publication_id": publication_id} if publication_id else {}),
        "cannot_confirm": ["SOURCE_FACTS_NOT_INDEPENDENTLY_VERIFIED", "PREDICTION_UNTESTED",
                           "HISTORICAL_PIT_NOT_VALIDATED"],
    }, data)
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > _MAX_CATALOG_RESPONSE:
        raise ValueError("FROZEN_MAPPING_CATALOG_RESPONSE_SIZE_INVALID")
    sys.stdout.buffer.write(raw)


def native_mapping_catalog(publications, query, research_use, offset, limit, *, snapshot=None):
    record, ledger = None, None
    if publications:
        if snapshot:
            suffix = f"/{KIND}/{CONTEXT_SLOT}"
            dates = sorted((key.split("/", 1)[0] for key in snapshot.references if key.endswith(suffix)), reverse=True)
        else:
            dates = publications.dates_for(KIND, CONTEXT_SLOT)
        for day in dates:
            candidate = (publications.read_pinned(snapshot, day, KIND, CONTEXT_SLOT) if snapshot else
                         publications.read(day, KIND, CONTEXT_SLOT))
            if candidate is None:
                continue
            source = candidate["payload"].get("us_issuer_observations")
            if isinstance(source, dict) and source.get("schema") == _ISSUER_SCHEMA and source.get("rows"):
                record, ledger = candidate, source
                break
    query, research_use = (query or "").strip(), research_use or ""
    rows = ledger["rows"] if ledger else []
    revision = record["publication_id"] if record else None
    total_scope = len(rows)
    items = []
    for ordinal, row in enumerate(rows, 1):
        code = row["hk_symbol"].removesuffix(".HK")
        asset, name = row["us_symbol"], row["name"]
        relation_id = f"NATIVE:{code}:{asset}"
        if research_use not in ("", _USE) or (query and not any(
            query.casefold() in value.casefold() for value in (code, row["hk_symbol"], f"HK.{code}", asset, name, relation_id)
        )):
            continue
        source = row["relation_source"]
        details = {"type": row["relation_type"], "fact": "同一发行人双市场挂牌",
                   "url": source["url"], "information_date": source["published_date"],
                   "evidence_strength": "已绑定原生发行人档案",
                   "evidence_reason": f"原始来源 SHA-256 {source['sha256']}",
                   "relation_verification": "NATIVE_SOURCE_BOUND", "audit_only": "研究参考"}
        relation = {"review_detail_level": "FULL", "relation_id": relation_id,
                    "source_review_status": "NOT_PROCESSED", "independent_verification": "NOT_RUN",
                    "research_use": _USE, "review_revision": None, "recovery_v2r1": None,
                    "source_row": ordinal, "hk_code": code, "us_symbol": asset, "source_record": details,
                    "fact_review_status": "PENDING", "prediction_eligible": False,
                    "prediction_validation": "UNTESTED", "historical_PIT": "NOT_VALIDATED"}
        items.append({"ordinal": ordinal, "hk_code": code, "name": name, "english_name": None,
                      "source_record": {"关系意义": "仅展示本次原生挂牌事实范围，未接入历史 667 只目录。"},
                      "relation_count": 1, "source_reviewed_relation_count": 0,
                      "unprocessed_relation_count": 1, "relations": [relation]})
    source_name = (f"18874 原生同发行人挂牌 · {total_scope} 条；旧 667 只目录未接入"
                   if ledger else "未找到已校验的原生发行人挂牌档案")
    data = {
        "catalog_id": "v4.native_workbench_us_issuer_catalog.v1",
        "catalog_state": "STRUCTURE_VALID_ONLY",
        "catalog_integrity_sha256": revision,
        "query": query, "research_use": research_use, "total": len(items),
        "offset": offset, "limit": limit, "items": items[offset:offset + limit],
        "safety": _SAFETY,
        "source": {"package_name": source_name, "package_sha256": revision,
                   "membership_snapshot": f"美股 {ledger['session_date']} 收盘 · 仅原生挂牌样本" if ledger else None,
                   "membership_sha256": None, "manifest": "原生发布 SHA 已校验" if ledger else "待核",
                   "zip_crc": "不适用（非 ZIP）", "package_member_count": "不适用",
                   "source_scope": "DIRECT_ISSUER_OBSERVATIONS_ONLY", "is_membership_snapshot": False},
        "coverage": {"membership_count": total_scope, "relation_row_count": total_scope,
                     "stocks_with_relations": total_scope},
        "source_claims": {"main_table_a_progress": "旧目录未接入",
                          "old_matrix_comparison": "NOT_RUN", "independent_fact_verification": "NOT_RUN",
                          "main_table_a_prediction_state": "UNTESTED"},
        "review_progress": {"source_reviewed_relations": None, "unprocessed_relations": None,
                            "source_reviewed_stocks": None, "all_original_relations_processed_stocks": None,
                            "independently_verified_relations": None, "independent_verification": "NOT_RUN",
                            "research_use_counts": None},
        "review_source": None, "recovery_v2r1": None,
    }
    return manager_envelope({"status": "PARTIAL" if ledger else "CANNOT_CONFIRM",
                             **({"publication_id": snapshot.publication_id} if snapshot else {}),
                             "cannot_confirm": ["LEGACY_667_STOCK_CATALOG_NOT_BOUND", "PREDICTION_UNTESTED",
                                                "HISTORICAL_PIT_NOT_VALIDATED",
                                                *([] if ledger else ["NATIVE_ISSUER_LEDGER_NOT_BOUND"])]}, data)
