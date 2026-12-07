"""Read the release-bound original owner evidence for the isolated workbench."""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import re
from pathlib import Path

from v4_core.composite_manifest import read_json_file
from v4_core.read_models.legacy_workbench_score_action import FLAGS, read_score_action

_SCOPE = "EXACT_ORIGINAL_WORKBENCH_OWNER"
_RULE_GROUPS = frozenset({"nav_breakout", "nav_pullback", "nav_smallk", "original"})
_ANCHOR_CONFLICT = "OLD_DESCRIPTOR_AND_NEW_FILTER_ANCHOR_DIFFER"


def compact(value):
    if not isinstance(value,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',value) or date.fromisoformat(value).isoformat()!=value:
        raise ValueError('WORKBENCH_ISO_DATE_REQUIRED')
    return value.replace('-','')


def _formula_f10_source_detail(stock, day):
    """Whitelist two explicit labels from the exact, already verified F10 stock object."""
    result = dict(main_business=None, shareholder_record_date=None)
    text = stock.get('source_text')
    category = stock.get('category')
    if (not isinstance(text, str) or len(text) > 64_000 or not isinstance(category, dict) or category.get('name') != '最新提示'
            or hashlib.sha256(text.encode('utf-8')).hexdigest() != stock.get('source_text_sha256')):
        return result
    lines = [line.strip(' ｜|\t') for line in text.splitlines()[:100]]
    descriptions = {match.group(1).strip() for line in lines
                    if (match := re.fullmatch(r'★主营业务\s*[:：]\s*([^★｜|]{1,320})', line))}
    if len(descriptions) == 1:
        result['main_business'] = descriptions.pop() or None
    financials = stock.get('financials')
    holder_count = financials.get('holder_count') if isinstance(financials, dict) else None
    reported_dates = set()
    for line in lines:
        match = re.match(r'★股东户数变化\s*[:：]\s*(?:截止|截至)(\d{4}-\d{2}-\d{2})[,，]\s*'
                         r'(?:公司)?股东(?:人数|数)\s*(\d{1,9})(?=[户人,，\s]|$)', line)
        if match is None or isinstance(holder_count, bool) or int(match.group(2)) != holder_count:
            continue
        try:
            if compact(match.group(1)) <= day:
                reported_dates.add(match.group(1))
        except ValueError:
            continue
    if len(reported_dates) == 1:
        result['shareholder_record_date'] = reported_dates.pop()
    return result


class WorkbenchOwnerEvidence:
    """The release pins only references, so no owner state is copied or updated."""

    def __init__(self, spec, private_root):
        if not isinstance(spec, dict) or set(spec) != {"root", "days"}:
            raise ValueError("WORKBENCH_OWNER_EVIDENCE_BINDING_INVALID")
        self.root = Path(spec["root"])
        days = spec["days"]
        if (not self.root.is_absolute() or self.root.resolve(strict=True) != self.root
                or not self.root.is_dir() or self.root == private_root or self.root in private_root.parents
                or private_root in self.root.parents or not isinstance(days, dict) or not 1 <= len(days) <= 31):
            raise ValueError("WORKBENCH_OWNER_EVIDENCE_ROOT_INVALID")
        self.days = days
        for day, binding in days.items():
            compact(day)
            if (not isinstance(binding, dict) or set(binding) != {"numeric_manifest", "f10_receipt", "score_action"}
                    or not binding["f10_receipt"] and not binding["score_action"]):
                raise ValueError("WORKBENCH_OWNER_EVIDENCE_DAY_INVALID")
            self.reference(binding["numeric_manifest"])
            if binding["f10_receipt"] is not None:
                self.reference(binding["f10_receipt"])
            if binding["score_action"] is not None:
                self.reference(binding["score_action"]["index"])

    def reference(self, ref):
        if not isinstance(ref, dict) or not re.fullmatch(r"[a-f0-9]{64}", str(ref.get("sha256", ""))):
            raise ValueError("WORKBENCH_OWNER_REFERENCE_INVALID")
        path = Path(ref["path"])
        if not path.is_absolute() or not path.is_relative_to(self.root) or path.resolve() != path:
            raise ValueError("WORKBENCH_OWNER_REFERENCE_OUTSIDE_ROOT")
        return path.relative_to(self.root)

    def read(self, ref):
        value, digest = read_json_file(self.root, self.reference(ref))
        if digest != ref["sha256"] or not _safe(value):
            raise ValueError("WORKBENCH_OWNER_REFERENCE_SHA_OR_SAFETY_CONFLICT")
        return value

    def _numeric_manifest(self, record, binding):
        numeric = binding["numeric_manifest"]
        source_day = record["trade_date"]
        eval_ref = record["payload"]["source_refs"]["formula_evaluation"]
        manifest = self.read(numeric)
        if (manifest.get("schema_version") != "v4.a_share.daily_product_manifest.v1"
                or manifest.get("sample_only") is not False
                or manifest.get("data_date") != compact(source_day)
                or manifest.get("status") not in {"READY", "PARTIAL_WITH_ROWS"}
                or manifest.get("source_generation") != eval_ref["numeric_generation"]
                or manifest.get("input_sha256") != eval_ref["numeric_input_sha256"]
                or numeric["sha256"] != eval_ref["numeric_manifest_sha256"]
                or eval_ref["evaluation_date"] != source_day
                or record["payload"]["source_refs"]["selector_close"]["sha256"] != eval_ref["numeric_selector_sha256"]):
            raise ValueError("WORKBENCH_OWNER_NATIVE_IDENTITY_CONFLICT")
        return numeric, manifest, eval_ref

    def _product(self, record, binding):
        numeric, manifest, eval_ref = self._numeric_manifest(record, binding)
        return {"data_date": manifest["data_date"], "source_generation": manifest["source_generation"],
                "manifest": numeric,
                "source_identity": {"input_sha256": manifest["input_sha256"],
                                    "selector_artifact_sha256": eval_ref["numeric_selector_sha256"]}}

    def rules(self, record, symbol):
        """Read one signed numeric checkpoint and separate unresolved rules from its market data."""
        source_day = record["trade_date"]
        result = {"symbol": symbol, "source_date": source_day, "status": "CANNOT_CONFIRM",
                  "cannot_confirm": ["BOUND_ORIGINAL_RULE_EVIDENCE_UNAVAILABLE"]}
        binding = self.days.get(source_day)
        if binding is None or not re.fullmatch(r"\d{6}[.](?:SH|SZ|BJ)", symbol):
            return result
        try:
            numeric, manifest, eval_ref = self._numeric_manifest(record, binding)
            product_ref = manifest["artifact"]
            product = self.read(product_ref)
            day, generation = manifest["data_date"], manifest["source_generation"]
            identity = product["source_identity"]
            if (product["schema_version"] != "v4.a_share.daily_product.v1" or product["sample_only"] is not False
                    or product["data_date"] != day or product["source_generation"] != generation
                    or product["status"] != manifest["status"]
                    or identity["generation"] != generation or str(identity["asof"]) != day
                    or identity["input_sha256"] != manifest["input_sha256"]
                    or identity["selector_artifact_sha256"] != eval_ref["numeric_selector_sha256"]):
                raise ValueError("RULE_PRODUCT_IDENTITY_CONFLICT")
            ref = product["row_refs"].get(symbol)
            if ref is None:
                return {**result, "cannot_confirm": ["SYMBOL_NOT_IN_BOUND_NUMERIC_PRODUCT"]}
            row = self.read(ref)
            evaluation = row["evaluation"]
            layers = evaluation["layers"]
            if (row["symbol"] != symbol or row["data_date"] != day or evaluation["symbol"] != symbol
                    or str(evaluation["asof"]) != day or layers.keys() != _RULE_GROUPS):
                raise ValueError("RULE_ROW_IDENTITY_CONFLICT")
            groups = {}
            for key, layer in layers.items():
                status, reasons = layer["status"], layer["reasons"]
                if status not in {"TRUE", "FALSE", "UNKNOWN"} or not isinstance(reasons, list) or any(
                    not isinstance(code, str) or not code for code in reasons
                ):
                    raise ValueError("RULE_GROUP_STATUS_INVALID")
                groups[key] = {"status": status, "reason_codes": reasons}
            pending = {group for group, item in groups.items() if item["status"] == "UNKNOWN"}
            if pending != set(filter(None, row["pending_groups"].split("|"))):
                raise ValueError("RULE_PENDING_GROUPS_CONFLICT")
            reasons = sorted({code for group in pending for code in groups[group]["reason_codes"]})
            if "UNKNOWN_SOURCE_ADMISSION" in reasons:
                disposition = "SOURCE_ADMISSION_QUARANTINED"
            elif _ANCHOR_CONFLICT in reasons:
                disposition = "ANCHOR_APPLICABILITY_PENDING"
            elif pending:
                disposition = "NUMERIC_OR_RISK_EVIDENCE_PENDING"
            else:
                disposition = "RULES_ASSESSED"
            return {"symbol": symbol, "source_date": source_day, "status": disposition,
                    "numeric_manifest_sha256": numeric["sha256"], "numeric_product_sha256": product_ref["sha256"],
                    "row_sha256": ref["sha256"], "source_generation": generation,
                    "source_input_sha256": manifest["input_sha256"], "groups": groups,
                    "pending_groups": sorted(pending), "cannot_confirm": reasons,
                    **({"formal_exemption_status": "CANNOT_CONFIRM"}
                       if disposition == "SOURCE_ADMISSION_QUARANTINED" else {})}
        except (AttributeError, KeyError, OSError, TypeError, ValueError):
            return {**result, "cannot_confirm": ["BOUND_ORIGINAL_RULE_EVIDENCE_INVALID"]}

    def score(self, record, symbol):
        """Use the unmodified original calculation owner's readback routine."""
        source_day = record["trade_date"]
        binding = self.days.get(source_day)
        if binding is None or binding["score_action"] is None:
            return None
        try:
            product = self._product(record, binding)
            descriptor = binding["score_action"]
            if not _safe(descriptor):
                raise ValueError("WORKBENCH_OWNER_SCORE_DESCRIPTOR_UNSAFE")
            score = read_score_action(self.root, descriptor, product, source_day, symbol)
            return {**score, "owner_evidence": _owner_identity(product)}
        except (KeyError, OSError, TypeError, ValueError):
            return {"status": "CANNOT_CONFIRM", "reason": "BOUND_ORIGINAL_SCORE_EVIDENCE_INVALID", "row": None}

    def f10(self, record, symbol):
        source_day = record["trade_date"]
        binding = self.days.get(source_day)
        if binding is None or binding["f10_receipt"] is None:
            return None
        try:
            product = self._product(record, binding)
            day = product["data_date"]
            owner = _owner_identity(product)
            ref = binding["f10_receipt"]
            receipt = self.read(ref)
            expected = {"data_date": day, "source_generation": owner["source_generation"],
                        "input_sha256": owner["input_sha256"]}
            selector = product["source_identity"]["selector_artifact_sha256"]
            if (receipt.get("schema") != "v4.a_share.f10_daily_receipt.v1"
                    or receipt.get("status") not in {"COMPLETE", "PARTIAL"}
                    or receipt.get("numeric_manifest") != product["manifest"]
                    or receipt.get("selector_sha256") != selector
                    or receipt.get("historical_PIT") is not False
                    or receipt.get("captured_as_current_knowledge") is not True
                    or any(receipt.get(key) != value for key, value in expected.items())):
                raise ValueError("WORKBENCH_OWNER_F10_RECEIPT_CONFLICT")
            checkpoint = self.read(receipt["checkpoint"])
            identity = checkpoint["identity"]
            if (identity.get("selector_sha256") != selector
                    or any(identity.get(key) != value for key, value in expected.items())):
                raise ValueError("WORKBENCH_OWNER_F10_CHECKPOINT_CONFLICT")
            result = {"data_date": day, "source_generation": owner["source_generation"], "receipt": ref,
                      "owner_evidence": owner, "historical_PIT": False, "f10": None}
            stock_ref = checkpoint["items"].get(symbol)
            if stock_ref is None:
                return {**result, "status": "CANNOT_CONFIRM_SOURCE_GAP"}
            stock = self.read(stock_ref)
            if stock.get("symbol") != symbol:
                raise ValueError("WORKBENCH_OWNER_F10_SYMBOL_CONFLICT")
            result["stock_ref"] = stock_ref
            if stock.get("status") != "OBSERVED" or stock.get("historical_PIT") is not False:
                return {**result, "status": "CANNOT_CONFIRM_SOURCE_GAP"}
            if datetime.fromisoformat(stock["captured_at"]).utcoffset() is None:
                raise ValueError("WORKBENCH_OWNER_F10_CAPTURE_TIME_UNBOUND")
            projected = {key: stock.get(key) for key in ("captured_at", "source_updated_date", "finance_updated_date",
                         "concepts", "concept_status", "industry", "financials", "source_text_sha256")}
            if any(row.get("symbol") == symbol and any(
                    row.get("group_states", {}).get(group) == "TRUE" for group in ("b23_entry", "pb2_confirm"))
                   for row in record["payload"]["rows"]):
                projected["source_detail"] = _formula_f10_source_detail(stock, day)
            return {**result, "status": "OBSERVED", "f10": projected}
        except (KeyError, OSError, TypeError, ValueError):
            return {"status": "CANNOT_CONFIRM", "cannot_confirm": ["BOUND_ORIGINAL_F10_EVIDENCE_INVALID"], "f10": None}


def _safe(value):
    return all(value.get(key) is flag for key, flag in FLAGS.items())


def _owner_identity(product):
    return {"scope": _SCOPE, "source_generation": product["source_generation"],
            "input_sha256": product["source_identity"]["input_sha256"], "numeric_manifest": product["manifest"]}
