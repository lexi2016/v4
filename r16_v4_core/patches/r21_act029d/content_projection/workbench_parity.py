"""Read-only exact-day supplement router around the unchanged locked r21 app."""
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import stat
from urllib.parse import parse_qs

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from v4_core.api.workbench_formula_groups import read_formula_day

_DAYS = ("2026-11-26", "2026-11-27")
_ROUTE = re.compile(
    r"/api/v4/research/workbench/days/"
    r"(?P<day>2026-11-(?:26|27))"
    r"(?:/(?P<kind>formula-daily-k|single-research|f10)/(?P<symbol>\d{6}\.(?:SH|SZ|BJ)))?"
)
_FLAGS = ("production_allowed", "buy_gate_updated", "orders_sent")
_IDENTITY = ("source_date", "observation_date", "generation", "input_sha256",
             "revision", "numeric_manifest", "source_selector_sha256")
_MARK_IDENTITY = ("symbol", "source_date", "generation", "input_sha256", "numeric_manifest",
                  "selector", "snapshot", "formula_group_sha256", "price_basis", "volume_basis")
_MARK_SCHEMA = "V4_WORKBENCH_ORIGINAL_D35C_MARKS_V1"
_MARK_INDEX = "R21_WORKBENCH_D35C_MANIFEST_V1"
_MARK_CHUNK = "R21_WORKBENCH_D35C_CHUNK_V1"
_SCORE_SCHEMA = "v4.workbench.daily_kb_research.v1"
_SCORE_MISSING = "SYMBOL_NOT_MATERIALIZED_FOR_DATE"
_SCORE_LIMIT = 64 * 1024
_D27_SCORE_INDEX_SHA256 = "0ab4b25916e398387c4ca57913487c7b787af2e0a6fcb63c4e6aeae2c979bf0f"
_SHA = re.compile(r"[0-9a-f]{64}")
_SCORE_OWNER = Path.home() / (
    "Desktop/学习/因子工厂/research/a_daily_update_path_20261029_r1/"
    "dashboard_completion_r1/today_full_r1/daily_products/a_share"
)


def _safe(payload):
    return all(payload.get(key) is False for key in _FLAGS)


def _read(path, limit):
    if path.resolve(strict=True) != path:
        raise ValueError("WORKBENCH_PARITY_NOT_ISOLATED_REGULAR_FILE")
    descriptor=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(descriptor,"rb") as handle:
        metadata=os.fstat(handle.fileno())
        if not stat.S_ISREG(metadata.st_mode) or not 0<metadata.st_size<=limit:
            raise ValueError("WORKBENCH_PARITY_NOT_BOUNDED_REGULAR_FILE")
        raw=handle.read(limit+1)
    if not raw or len(raw)>limit:
        raise ValueError("WORKBENCH_PARITY_INVALID_SIZE")
    return json.loads(raw), sha256(raw).hexdigest()


def _local_score(item, identity, symbol):
    """Read the pinned D27 owner index and one exact-symbol score record."""
    day, generation = identity["source_date"].replace("-", ""), identity["generation"]
    score_root = _SCORE_OWNER / "score_action"
    try:
        index, index_sha = _read(score_root / "indexes" / f"{_D27_SCORE_INDEX_SHA256}.json", _SCORE_LIMIT)
        if (index_sha != _D27_SCORE_INDEX_SHA256 or index["schema"] != "v4.workbench.daily_score_action.v1"
                or index["data_date"] != day or index["source_generation"] != generation
                or index["input_sha256"] != identity["input_sha256"]
                or index["source_selector_sha256"] != identity["source_selector_sha256"]
                or index["historical_PIT"] is not False or index["RESEARCH_ONLY"] is not True or not _safe(index)):
            return None
        entry = index["items"].get(symbol)
        if entry is None:
            return None
        row_sha = entry["sha256"]
        if not _SHA.fullmatch(row_sha):
            return None
        row_path = score_root / "records" / f"{row_sha}.json"
        if row_path != Path(entry["path"]):
            return None
        row, actual_sha = _read(row_path, _SCORE_LIMIT)
        reference = index["numeric_manifest"]
        manifest_path = Path(reference["path"])
        owner_dir = _SCORE_OWNER / "versions" / day / generation
        if manifest_path.name != "manifest.json" or manifest_path.parent.parent != owner_dir:
            return None
        manifest, manifest_sha = _read(manifest_path, _SCORE_LIMIT)
        if (manifest_sha != reference["sha256"] or manifest.get("data_date") != day
                or manifest.get("source_generation") != generation
                or manifest.get("input_sha256") != identity["input_sha256"]
                or manifest.get("RESEARCH_ONLY") is not True or not _safe(manifest)):
            return None
        if (actual_sha != row_sha or not isinstance(row, dict) or row.get("status") != "MATERIALIZED"
                or row.get("symbol") != symbol or row.get("trade_date") != day
                or row.get("RESEARCH_ONLY") is not True or row.get("historical_PIT") is not False
                or not _safe(row) or not isinstance(row.get("hold_score"), dict)
                or not isinstance(row.get("action"), dict)):
            return None
        cache_identity = row["cache_identity"]
        rules = cache_identity["rules"]
        price = cache_identity["price_basis"]
        action_sha = rules["a_share_kb_action_v1.json"]
        hold_sha = rules["a_share_kb_hold_score_v1.json"]
        if (cache_identity.get("symbol") != symbol or cache_identity.get("trade_date") != day
                or price != index["price_basis"] or price.get("price_basis") != "QFQ_ASOF"
                or price.get("asof_date") != int(day)
                or rules != index["rules"]
                or not _SHA.fullmatch(action_sha) or not _SHA.fullmatch(hold_sha)):
            return None
        return {
            **item, "schema": _SCORE_SCHEMA, "status": "MATERIALIZED", "reason": None, "row": row,
            "observation_date": identity["observation_date"], "historical_PIT": False, "RESEARCH_ONLY": True,
            "rules": rules, "price_basis": price, "action_contract_sha256": action_sha,
            "hold_score_contract_sha256": hold_sha, "score_index_sha256": index_sha, "score_row_sha256": row_sha,
            "score_source": {"kind": "V4_LOCAL_OWNER_EXACT_DAY_READ_ONLY", "numeric_manifest": reference,
                             "source_date": identity["source_date"], "generation": generation,
                             "input_sha256": index["input_sha256"],
                             "source_selector_sha256": index["source_selector_sha256"]},
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


class WorkbenchParity:
    def __init__(self, app, data):
        self.app=app
        self.formula_root=Path(data)/"workbench_formula_groups"
        root=Path(data)/"workbench_parity"
        self.documents={}
        if not root.exists():
            return
        index, _ = _read(root/"index.json",8192)
        if index.get("schema") != "R21_WORKBENCH_PARITY_MANIFEST_V1" or not _safe(index):
            raise ValueError("WORKBENCH_PARITY_INDEX_INVALID")
        dates=index["dates"]
        if not set(dates) <= set(_DAYS):
            raise ValueError("WORKBENCH_PARITY_DATES_OUT_OF_SCOPE")
        for day,digest in dates.items():
            payload, actual = _read(root/f"{day}.json",16*1024*1024)
            if (digest!=actual or not _safe(payload) or payload.get("natural_verified") is not False
                or payload.get("schema")!="R21_WORKBENCH_PARITY_V1" or payload["identity"]["source_date"]!=day):
                raise ValueError("WORKBENCH_PARITY_SOURCE_HASH_OR_DAY_INVALID")
            self.documents[day]=payload
        self._load_original_marks(root/"d35c",dates)

    def _load_original_marks(self, root, base_hashes):
        if not root.exists():
            return
        index,_=_read(root/"index.json",8192)
        if index.get("schema")!=_MARK_INDEX or not _safe(index) or not set(index["dates"])<=set(self.documents):
            raise ValueError("WORKBENCH_D35C_INDEX_INVALID")
        for day,source in index["dates"].items():
            if source["base_sha256"]!=base_hashes[day] or not 1<=len(source["chunks"])<=8:
                raise ValueError("WORKBENCH_D35C_BASE_IDENTITY_CONFLICT")
            symbols=self.documents[day]["per_symbol"]
            seen=set()
            for sequence,expected in enumerate(source["chunks"]):
                value,digest=_read(root/f"{day}-{sequence:02}.json",4*1024*1024)
                if (digest!=expected or value.get("schema")!=_MARK_CHUNK or value.get("source_date")!=day
                        or value.get("base_sha256")!=base_hashes[day] or not _safe(value)
                        or not 1<=len(value["items"])<=50):
                    raise ValueError("WORKBENCH_D35C_CHUNK_IDENTITY_CONFLICT")
                for symbol,marks in value["items"].items():
                    chart=symbols.get(symbol,{}).get("formula-daily-k",{})
                    if (not chart or symbol in seen or "original_marks" in chart
                            or marks.get("schema")!=_MARK_SCHEMA
                            or marks.get("status") not in {"READY","PARTIAL_WITH_UNKNOWN","CANNOT_CONFIRM"}
                            or any(marks.get(key)!=chart[key] for key in _MARK_IDENTITY)):
                        raise ValueError("WORKBENCH_D35C_SYMBOL_IDENTITY_CONFLICT")
                    chart["original_marks"]=marks
                    seen.add(symbol)
            if len(seen)!=source["added_count"]:
                raise ValueError("WORKBENCH_D35C_COVERAGE_CONFLICT")

    def resolve(self, path, args):
        match=_ROUTE.fullmatch(path)
        if not match or match["day"] not in self.documents:
            return None
        day,kind,symbol=match["day"],match["kind"],match["symbol"]
        if set(args)-{"revision"} or len(args.get("revision",[]))>1:
            return JSONResponse({"detail":"WORKBENCH_PARITY_QUERY_NOT_BOUND"},status_code=404)
        supplement=self.documents[day]
        identity=supplement["identity"]
        if args.get("revision",[identity["revision"]]) != [identity["revision"]]:
            return JSONResponse({"detail":f"WORKBENCH_REVISION_NOT_MATERIALIZED:{day}"},status_code=404)
        native=read_formula_day(self.formula_root,day)
        if (native is None or any(native.get(key)!=identity[key] for key in _IDENTITY)
                or native.get("formula_groups",{}).get("artifact",{}).get("sha256")!=supplement["formula_roster_sha256"]):
            return JSONResponse({"detail":f"WORKBENCH_PARITY_SOURCE_IDENTITY_MISMATCH:{day}"},status_code=409)
        quote=supplement["source_close_reference"]
        if (not _safe(quote) or quote.get("quote_role")!="SOURCE_DATE_CLOSE_REFERENCE"
                or quote.get("source_date") != day or quote.get("generation")!=identity["generation"]
                or quote.get("input_sha256")!=identity["input_sha256"]
                or quote.get("numeric_manifest")!=identity["numeric_manifest"]
                or quote.get("selector",{}).get("sha256")!=identity["source_selector_sha256"]
                or not set(quote["rows"])<={row["symbol"] for row in native["rows"] if row["eligible_candidate"]}):
            return JSONResponse({"detail":f"WORKBENCH_PARITY_CLOSE_SOURCE_MISMATCH:{day}"},status_code=409)
        if kind is None:
            return JSONResponse({**native,"source_close_reference":quote},headers={"Cache-Control":"no-store"})
        item=supplement["per_symbol"].get(symbol,{}).get(kind)
        if item is not None:
            if (not _safe(item) or item["symbol"]!=symbol or item.get("source_date",day)!=day
                    or item["input_sha256"]!=identity["input_sha256"]
                    or item.get("generation",item.get("source_generation"))!=identity["generation"]):
                return JSONResponse({"detail":"WORKBENCH_PARITY_SYMBOL_SOURCE_MISMATCH"},status_code=409)
            if (day == "2026-11-27" and kind == "single-research" and item.get("status") == "UNKNOWN"
                    and item.get("reason") == _SCORE_MISSING and item.get("row") is None
                    and item.get("numeric_manifest") == identity["numeric_manifest"]
                    and any(row.get("symbol") == symbol and row.get("eligible_candidate") is True
                            for row in native["rows"])):
                item = _local_score(item, identity, symbol) or item
            return JSONResponse(item,headers={"Cache-Control":"no-store"})
        # r21's native f10 handler is a READY shell without evidence. Keep the
        # actual per-date gap observable even for an unbound or unadmitted stock.
        common={"symbol":symbol,"source_date":day,"data_date":day.replace("-",""),
                "input_sha256":identity["input_sha256"],"source_generation":identity["generation"],
                "historical_PIT":False,"RESEARCH_ONLY":True,**dict.fromkeys(_FLAGS,False)}
        if kind=="f10":
            return JSONResponse({**common,"status":"NOT_MATERIALIZED","reason":"EXACT_DATE_ISOLATED_F10_NOT_BOUND"},
                                headers={"Cache-Control":"no-store"})
        if kind=="single-research":
            return JSONResponse({**common,"schema":"v4.workbench.daily_kb_research.v1",
                "generation":identity["generation"],"numeric_manifest":identity["numeric_manifest"],
                "status":"UNKNOWN","reason":"EXACT_DATE_SINGLE_STOCK_RESEARCH_NOT_BOUND"},headers={"Cache-Control":"no-store"})
        return JSONResponse({"detail":"EXACT_DATE_ISOLATED_DAILY_CHART_NOT_BOUND"},status_code=404)

    async def __call__(self, scope, receive, send):
        if scope.get("type")=="http" and scope.get("method") in {"GET","HEAD"}:
            args=parse_qs(scope["query_string"].decode("latin-1"),keep_blank_values=True)
            response=await run_in_threadpool(self.resolve,scope["path"],args)
            if response is not None:
                if scope["method"]=="HEAD":
                    response.body=b""
                return await response(scope,receive,send)
        return await self.app(scope,receive,send)
