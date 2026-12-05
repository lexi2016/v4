"""Natural DIAG_HLC_C2C_V1 Step 1, 2026-12-07 through 2026-12-21 HKT."""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import tempfile
import types
import zipfile
from pathlib import Path

import diag_hlc_c2c_v1 as frozen
import diag_hlc_step1_labels as labels
import diag_hlc_step1_sources as sources

SCHEMA = "DIAG_HLC_C2C_V1_STEP1_NATURAL"
DAY_NAMES = (7,8,9,10,11,14,15,16,17,18,21)
SESSIONS = tuple(dt.date(2026,12,d) for d in DAY_NAMES)
SIGNAL_DAYS = SESSIONS[:5]
ORIGIN = Path(__file__).resolve()
REPO = ORIGIN.parents[3]
PATH3 = REPO / "research/hk_stock_connect/daily_topk_path3"
STATE_ROOT = REPO.parent / "state"
PIN = "08f42d490986156cca18c9d4909f9b96cac3a8f1f6ae7f08dcdc916c0b2ba2e7"
INITIAL = dt.time(16,30)
PREFERRED = dt.time(19,30)
ABSOLUTE = dt.time(23,59)
PARTIAL = "SOURCE_OR_CERTIFICATION_UNAVAILABLE"
GUARDS = {"STRICT_PIT":True,"RESEARCH_ONLY":True,"FIT":0,"P5.15":"0/0/0/0","V2.1":0,
          "SEALED_OOT_V2_TOUCH":0,"production_allowed":False,"buy_gate_updated":False,
          "orders_sent":False,"formal_rows":0,"T0":None,"NO_GO":True,"position_management":False,
          "Step0_policy":"HOLD_AND_FIX","Path3_schedule_changed":False}
SOURCE_VERSION = "diag-step1-authority.v1"
require = frozen.require


def now_hk():
    return dt.datetime.now(frozen.HK)


def cutoff(day, time):
    return dt.datetime.combine(day,time,frozen.HK)


def timely_window(instant):
    day = instant.astimezone(frozen.HK).date()
    return day in SESSIONS and cutoff(day,INITIAL) <= instant < cutoff(day,ABSOLUTE)


def partition(day, instant):
    if instant < cutoff(day,INITIAL) or instant > cutoff(day,ABSOLUTE):
        return None
    return "BY_1930_HKT" if instant <= cutoff(day,PREFERRED) else "LATE_WITHIN_2359_HKT"


class IntegrityError(RuntimeError):
    pass


class Path3Guard:
    def __init__(self, baseline, pin):
        self.baseline = frozen.safe_file(baseline,100_000)
        blob = self.baseline.read_bytes()
        require(pin == PIN and frozen.digest(blob) == PIN, "Path3 independent baseline pin mismatch")
        self.baseline_bytes = blob
        self.hashes = frozen.no_duplicate_json(blob)
        prefix = PATH3.relative_to(REPO)
        require(len(self.hashes) == 15 and all(Path(path).is_relative_to(prefix) and ".." not in Path(path).parts
                and frozen.looks_like_sha(pin) for path,pin in self.hashes.items()), "Path3 baseline scope mismatch")

    def __call__(self):
        try:
            require(self.baseline.read_bytes() == self.baseline_bytes, "Path3 baseline changed during execution")
            actual = {str(p.relative_to(REPO)) for p in PATH3.rglob("*") if p.is_file()}
            require(actual == self.hashes.keys(), "Path3 exact 15-file set changed")
            for path,pin in self.hashes.items():
                artifact = frozen.safe_file(REPO/path,2_000_000)
                require(artifact.is_relative_to(PATH3) and frozen.digest(artifact.read_bytes()) == pin,
                        f"Path3 SHA mismatch: {path}")
        except (ValueError,OSError) as exc:
            raise IntegrityError(str(exc)) from exc
        return PIN

    def quote_parser(self):
        file = PATH3/"hkex_day_quote_r1.py"
        raw = file.read_bytes()
        require(self.hashes[str(file.relative_to(REPO))] == frozen.PARSER_SHA == frozen.digest(raw),
                "frozen parser SHA mismatch")
        module = types.ModuleType("natural_pinned_hkex_parser")
        exec(compile(raw,str(file),"exec"),module.__dict__)
        return module.parse


def class_rows(members, sse, master):
    result = {}
    for code in sorted(members):
        published = master.get(code,{})
        value = published.get("class_status",frozen.AssetClass.UNVERIFIED.value)
        if sse.get(code) == "ETF":
            require(value != frozen.AssetClass.ORDINARY_EQUITY.value, f"conflicting same-day ordinary/ETF source {code}")
            value = frozen.AssetClass.ETF.value
        result[code] = value
    return result


def missing_certified_quotes(assets, quotes):
    def explicit(row):
        if row.get("quote_status") == "SUSPENDED":
            return True
        if row.get("quote_status") == "NO_TRADE_OR_INCOMPLETE":
            return row.get("volume") == 0 and row.get("turnover_reported") == 0
        if row.get("quote_status") != "TRADED":
            return False
        c,h,l,turn = (row.get(k) for k in ("closing","high","low","turnover_reported"))
        return all(frozen.finite(x) for x in (c,h,l,turn)) and 0<l<=c<=h and turn>=0

    return sorted(code for code,kind in assets.items()
                  if kind==frozen.AssetClass.ORDINARY_EQUITY.value and not explicit(quotes.get(code,{})))


def observed_rank(assets, quotes, shorts):
    enum_assets = {ticker:frozen.AssetClass(value) for ticker,value in assets.items()
                   if value != "EXPLICIT_NONORDINARY_EXCLUDED"}
    # The hash-frozen rank implementation only returns a truncated view. Expanding the
    # view in a local namespace exposes the unchanged scores of the full frozen cohort.
    namespace = frozen.rank.__globals__ | {"TOP_K":max(len(enum_assets),frozen.TOP_K)}
    full_view = types.FunctionType(frozen.rank.__code__,namespace)
    report = full_view(enum_assets,quotes,shorts,frozen.RankScope.CERTIFIED)
    rows = report.pop("Q5_rows")
    top = rows[:frozen.TOP_K]
    report["counts"].update(official_union=len(assets),Q5=len(top),Coverage_K=len(top)/frozen.TOP_K)
    report["explicit_nonordinary_excluded_tickers"] = sorted(ticker for ticker,value in assets.items()
                                                 if value == "EXPLICIT_NONORDINARY_EXCLUDED")
    return {"N_TopK":len(top),"Q5_score":abs(top[-1]["score"]) if len(top)==frozen.TOP_K else None,
            "Top5_rows":top,"top5":[row["ticker"] for row in top],
            "cohort":[{"ticker":row["ticker"],"score":row["score"]} for row in rows],
            "funnel":report,"score_basis":"FROZEN_STEP0_EQUAL_WEIGHT_CERTIFIED_POSITIVE_ONLY"}


def unload(path):
    return frozen.no_duplicate_json(path.read_bytes())


def response_records(day_root):
    attempts = day_root/"attempts"
    if not attempts.is_dir():
        return []
    records = []
    for path in sorted(attempts.glob("*/manifest.json")):
        commit = path.parent/"attempt_commit.json"
        if not commit.is_file():
            continue
        payload = path.read_bytes()
        receipt = unload(commit)
        require(frozen.digest(payload)==receipt["manifest_sha256"],"immutable attempt manifest changed")
        records.append((path.parent,frozen.no_duplicate_json(payload) | {"attempt_commit":receipt}))
    return records


def publish_json(path, document):
    """Exclusive immutable publish, with equal idempotent repeats."""
    payload = frozen.canonical(document)+b"\n"
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists():
        require(path.read_bytes()==payload, "immutable record would be overwritten")
        return
    fd,temporary = tempfile.mkstemp(prefix=".stage-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.link(temporary,path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def publish_live_final(path, record, day, clock):
    fd, tmp = tempfile.mkstemp(prefix=".stage-final-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(frozen.canonical(record)+b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        if partition(day,clock()) is None:
            return False
        os.link(tmp,path)
        linked_at = clock()
        if partition(day,linked_at) is None:
            path.unlink()
            return False
        return True
    finally:
        Path(tmp).unlink(missing_ok=True)


def open_snapshot(day_root, final):
    if final is None or final.get("attempt_id") is None:
        return None
    attempt_id = final["attempt_id"]
    require(re.fullmatch(r"[0-9T._-]+",attempt_id),"invalid immutable attempt identity")
    location = day_root/"attempts"/attempt_id/"manifest.json"
    blob = location.read_bytes()
    require(frozen.digest(blob)==final["attempt_sha256"],"immutable manifest pin changed")
    manifest = frozen.no_duplicate_json(blob)
    receipts = unload(location.parent/"attempt_commit.json")
    require(receipts["manifest_sha256"]==final["attempt_sha256"],"attempt commitment and final pointer differ")
    if final["status"]=="SEALED_DIAGNOSTIC":
        day = dt.date.fromisoformat(final["date"])
        require(partition(day,frozen.parse_time(final["sealed_at"])) is not None
                and partition(day,frozen.parse_time(receipts["committed_at"])) is not None,
                "accepted diagnostic outside natural sealed partition")
    for field in ("rank","marks"):
        if manifest[field] is not None:
            require(frozen.digest(frozen.canonical(manifest[field]))==manifest[f"{field}_sha256"],
                    f"{field} normalization commitment changed")
    return manifest


def final_states(state):
    output = {}
    for day in SESSIONS:
        root = state/"days"/day.isoformat()
        final = root/"final.json"
        if final.is_file():
            decision = unload(final)
            require(decision["date"]==day.isoformat(),"date partition modified")
            output[day] = decision,open_snapshot(root,decision)
    return output


def final_document(day, role, classification, attempt_path=None, reason=None):
    return {"schema":SCHEMA,"date":day.isoformat(),"role":role,"status":classification,"reason":reason,
            "attempt_id":attempt_path.parent.name if attempt_path else None,
            "attempt_sha256":frozen.digest(attempt_path.read_bytes()) if attempt_path else None,"guards":GUARDS}


def adjudicate(state, instant):
    for day in SESSIONS:
        day_root = state/"days"/day.isoformat()
        final = day_root/"final.json"
        if final.exists() or instant <= cutoff(day,ABSOLUTE):
            continue
        role = "SIGNAL" if day in SIGNAL_DAYS else "PATH"
        prior = response_records(day_root)
        if not prior:
            if role == "SIGNAL" or active_tickers(final_states(state),day):
                publish_json(final,final_document(day,role,"SCHEDULER_MISSED",
                                                   reason="NO_IMMUTABLE_ATTEMPT_BY_DEADLINE"))
            continue
        eligible = [(path,record) for path,record in prior
                    if record["attempt_commit"]["partition"] is not None and not (path/"late_final_refused.json").exists()]
        latest_path,latest = eligible[-1] if eligible else (None,None)
        publish_json(final,final_document(day,role,PARTIAL,
                                         latest_path/"manifest.json" if latest_path else None,
                                         "REQUIRED_EVIDENCE_INCOMPLETE_BY_DEADLINE"))


def stop_for_sources(finals):
    consecutive = []
    for day in SIGNAL_DAYS:
        if day not in finals:
            break
        status = finals[day][0]["status"]
        if status == "SEALED_DIAGNOSTIC":
            consecutive.clear()
        else:
            consecutive.append({"date":day.isoformat(),"status":status})
        if len(consecutive) == 2:
            return {"reason":"TWO_CONSECUTIVE_DAYS_WITHOUT_REQUIRED_SOURCE_CERTIFICATION","days":consecutive}
    return None


def active_tickers(finals, day):
    result = set()
    for signal,(decision,record) in finals.items():
        if decision["status"] != "SEALED_DIAGNOSTIC" or decision["role"] != "SIGNAL" or signal>=day:
            continue
        if SESSIONS.index(day)-SESSIONS.index(signal) <= 1+max(frozen.HORIZONS):
            result.update(row["ticker"] for row in record["rank"]["cohort"])
    return result


OTHER_INFO = re.compile(rb'<a\s+name\s*=\s*["\']other_info["\']\s*>OTHER INFORMATION</a>',re.I)
EX_HEADER = re.compile(rb'^\s*CODE\s+NAME OF STOCK\s+EX-ENTITLEMENT ITEM\s*$')
EX_ROW = re.compile(rb'^\s*(\d{1,5})\s+(\S.*)$')


def explicit_ex_entitlements(raw):
    """Only positive original rows, below the dated quote's official other_info anchor."""
    anchor = OTHER_INFO.search(raw)
    if not anchor:
        return {}
    lines = raw[anchor.end():anchor.end()+12_000].splitlines()
    first = next((i for i,line in enumerate(lines[:12])
                  if line.strip()==b"1. STOCKS EX-ENTITLEMENT TODAY"),None)
    if first is None:
        return {}
    heading = next((i for i in range(first+1,min(first+6,len(lines))) if EX_HEADER.fullmatch(lines[i])),None)
    if heading is None:
        return {}
    positives = {}
    current = None
    start_line = raw.count(b"\n",0,anchor.end())+1
    for i,line in enumerate(lines[heading+1:],heading+1):
        if not line.strip():
            if current is not None:
                break
            continue
        record = EX_ROW.fullmatch(line)
        if record:
            ticker = record[1].decode("ascii").zfill(5)
            current = {"source_line":start_line+i,"raw_lines":[line.decode("latin1")]}
            positives.setdefault(ticker,[]).append(current)
        elif current is not None and line.startswith(b"        "):
            current["raw_lines"].append(line.decode("latin1"))
        else:
            break
    return positives


def marks_for(quotes, positives=None):
    observed = positives or {}
    return {ticker:{"quote_status":row["quote_status"],"currency":row.get("currency"),"close":row.get("closing"),
                    "high":row.get("high"),"PRV_CLO_displayed":row.get("previous_close"),
                    "official_ex_flag":True if ticker in observed else None,"ex_source_rows":observed.get(ticker),
                    "ex_flag_reason":"EXPLICIT_OTHER_INFO_ROW" if ticker in observed else "NO_CERTIFIED_POSITIVE_EX_FLAG",
                    "action_status":"CONFIRMED_EX_ENTITLEMENT" if ticker in observed else "CANNOT_CONFIRM_ACTION_CARRY_IN"}
            for ticker,row in quotes.items()}


def acquire_day(state, day, role, supporting_codes, guard, clock, fetch=sources.request_source):
    day_root = state/"days"/day.isoformat()
    attempts = day_root/"attempts"
    attempts.mkdir(parents=True,exist_ok=True)
    initial = clock()
    deadline = cutoff(day,ABSOLUTE)
    require(initial.date()==day and timely_window(initial),"attempt outside live source window")
    name = initial.strftime("%Y-%m-%dT%H-%M-%S.%f")
    destination = attempts/name
    earlier = response_records(day_root)
    budget = sources.SESSION_DOWNLOAD_BUDGET-sum(r["download_bytes"] for _,r in earlier)
    stage = Path(tempfile.mkdtemp(prefix=".stage-",dir=attempts))
    acquisitions,errors,norm,reused = [],{},{},[]
    try:
        def get(kind,page=1):
            nonlocal budget
            require(clock()<deadline and budget>0,"deadline or session download budget reached")
            record = fetch(kind,day,page,clock,guard,budget,deadline)
            budget -= len(record.body)
            receipt = record.receipt
            if not (receipt["raw_sha256"] == frozen.digest(record.body)
                    and receipt["response_bytes"] == len(record.body)):
                raise IntegrityError("acquisition raw receipt mismatch")
            name_in_stage = f"{kind}-{page}.bin"
            if record.body:
                (stage/name_in_stage).write_bytes(record.body)
            acquisitions.append(receipt | {"body_file":name_in_stage if record.body else None})
            require(receipt["error"] is None and frozen.parse_time(receipt["first_seen_time"])<=deadline,
                    f"{kind} unavailable: {receipt['error'] or 'RECEIVED_AFTER_DEADLINE'}")
            return record.body

        def capture(kind,work):
            try:
                value = work()
            except (ValueError,KeyError,TypeError,IndexError,StopIteration,OSError,zipfile.BadZipFile) as exc:
                errors[kind] = f"{type(exc).__name__}: {exc}"
                return None
            norm[kind] = {"sha256":frozen.digest(frozen.canonical(value)),"validation_completed_at":clock().isoformat()}
            return value

        def collect_szse():
            expect,codes = sources.szse_page(get("szse_buyable"),day,1)
            for index in range(2,expect[0]+1):
                seen,listed = sources.szse_page(get("szse_buyable",index),day,index)
                require(seen==expect,"SZSE pages changed during observation")
                codes += listed
            require(len(codes)==len(set(codes))==expect[2],"SZSE union incomplete or duplicate")
            return sorted(codes)

        sse,szse,master = {},[],{}
        if role=="SIGNAL":
            master = capture("hkex_master",lambda:sources.master_rows(get("hkex_master"),day)) or {}
            sse = capture("sse_buyable",lambda:sources.sse_buyable(get("sse_buyable"),day)) or {}
            szse = capture("szse_buyable",collect_szse) or []
        members = set(sse)|set(szse)
        scoped = sorted(members | supporting_codes)
        parser = guard.quote_parser()

        def parse_quote_body(raw):
            require(scoped,"no date-certified ticker universe for quote parser")
            parsed = parser(raw,day,scoped)
            require(parsed["parser_version"]==frozen.PARSER_VERSION and parsed["asof"]==day.isoformat()
                    and parsed["raw_sha256"]==frozen.digest(raw),"raw quote scope or parser identity mismatch")
            return {"parsed":parsed,"exact_ex_entitlement_rows":explicit_ex_entitlements(raw)}

        def quotes():
            for previous,record in reversed(earlier):
                if record["attempt_commit"]["partition"] is None:
                    continue
                previous_receipt = next((r for r in record["acquisitions"]
                    if r["source_id"]=="hkex_quote" and not r["error"] and r["status"]==200
                    and r["url"]==sources.authorities(day)["hkex_quote"]
                    and frozen.parse_time(r["first_seen_time"]).date()==day),None)
                if previous_receipt is None:
                    continue
                body = frozen.safe_file(previous/previous_receipt["body_file"],sources.SRC_LIMITS["hkex_quote"])
                require(body.parent==previous,"reused raw outside immutable attempt")
                raw = body.read_bytes()
                if frozen.digest(raw)!=previous_receipt["raw_sha256"]:
                    raise IntegrityError("reused raw quote SHA mismatch")
                if not scoped:
                    raise ValueError("no date-certified ticker universe for quote parser; raw retained")
                try:
                    parsed = parse_quote_body(raw)
                except (ValueError,KeyError,TypeError):
                    continue
                reused.append({"from_attempt":previous.name,"acquisition":previous_receipt})
                return parsed
            return parse_quote_body(get("hkex_quote"))

        quote_result = capture("hkex_quote_and_short",quotes)
        parsed = quote_result["parsed"] if quote_result else None
        def announcements():
            body = get("hkexnews_actions")
            seen = frozen.parse_time(acquisitions[-1]["first_seen_time"])
            return sources.news_titles(body,day,seen)

        news = capture("hkexnews_actions",announcements)
        scores,marks = None,None
        missing_certified,missing_unknown,path_missing = [],[],[]
        if parsed:
            observed = {row["ticker"]:row for row in parsed["quotes"]}
            marks = marks_for(observed,quote_result["exact_ex_entitlement_rows"])
            path_missing = missing_certified_quotes(
                dict.fromkeys(supporting_codes,frozen.AssetClass.ORDINARY_EQUITY.value),observed)
            if role=="PATH" and path_missing:
                errors["maturity_quote_coverage"] = "FROZEN_COHORT_TICKER_HAS_NO_EXPLICIT_QUOTE_STATUS"
            if role=="SIGNAL" and master and sse and szse:
                assets = class_rows(members,sse,master)
                missing_certified = missing_certified_quotes(assets,observed)
                missing_unknown = sorted(code for code,kind in assets.items()
                                         if kind==frozen.AssetClass.UNVERIFIED.value and code not in observed)
                if missing_certified:
                    errors["positive_ordinary_quote_coverage"] = "CERTIFIED_ORDINARY_HAS_NO_EXPLICIT_QUOTE_STATUS"
                shorts = {row["ticker"]:row for row in parsed["shorts"]}
                scores = capture("rank_oracle",lambda:observed_rank(assets,observed,shorts))
                if scores:
                    counts = scores["funnel"]["counts"]
                    if counts["positive_class_certified"]==0:
                        errors["positive_ordinary_equity"] = "NO_DATED_POSITIVE_ORDINARY_SHARE_ROWS"
                    scores["official_membership"] = {"SSE":len(sse),"SZSE":len(szse),"union":len(members),
                                                      "intersection":len(set(sse)&set(szse))}
        guard()
        finished = clock()
        prepare_in_time = partition(day,finished) is not None
        candidate = prepare_in_time and not errors
        result_rank = scores if candidate else None
        manifest = {"schema":SCHEMA,"date":day.isoformat(),"role":role,
                    "status":"OBSERVATION_CANDIDATE" if candidate else PARTIAL,
                    "started_at":initial.isoformat(),"finished_at":finished.isoformat(),
                    "sealed_at":None,"partition":None,
                    "preferred_cutoff_hkt":"19:30","absolute_cutoff_hkt":"23:59",
                    "raw_first_seen_is_not_exchange_publication":True,
                    "guaranteed_action_carry_in_coverage":False,"source_contract_version":SOURCE_VERSION,
                    "errors":errors,"acquisitions":acquisitions,"reused":reused,"normalized":norm,
                    "rank":result_rank,"marks":marks if prepare_in_time else None,
                    "rank_sha256":frozen.digest(frozen.canonical(result_rank)) if result_rank is not None else None,
                    "source_coverage":{"SSE_buy_sell_N":len(sse) if "sse_buyable" in norm else None,
                                       "SZSE_buy_sell_N":len(szse) if "szse_buyable" in norm else None,
                                       "union_N":len(members) if {"sse_buyable","szse_buyable"}<=norm.keys() else None,
                                       "missing_certified_ordinary_quotes":missing_certified,
                                       "missing_unknown_class_quotes":missing_unknown,
                                       "missing_frozen_path_quotes":path_missing,
                                       "funnel":scores["funnel"]["counts"] if scores is not None else None,
                                       "rank_funnel_scope":"SOURCE_COVERAGE_ONLY_IF_UNSEALED"},
                    "marks_sha256":frozen.digest(frozen.canonical(marks)) if prepare_in_time and marks is not None else None,
                    "official_actions_headlines":news if prepare_in_time else None,
                    "download_bytes":sum(r["response_bytes"] for r in acquisitions),
                    "path3_baseline_sha256":PIN,"path3_pre_post_15_identical":guard.hashes,"guards":GUARDS}
        file = stage/"manifest.json"
        file.write_bytes(frozen.canonical(manifest)+b"\n")
        require(not destination.exists(),"attempt directory already committed")
        os.rename(stage,destination)
        guard()
        committed = clock()
        attempt_partition = partition(day,committed) if prepare_in_time else None
        published = destination/"manifest.json"
        publish_json(destination/"attempt_commit.json",
                     {"date":day.isoformat(),"committed_at":committed.isoformat(),"partition":attempt_partition,
                      "manifest_sha256":frozen.digest(published.read_bytes())})
        checked = clock()
        acceptance = partition(day,checked) if candidate and attempt_partition else None
        if acceptance is not None:
            final_receipt = final_document(day,role,"SEALED_DIAGNOSTIC",published)
            final_receipt.update(sealed_at=checked.isoformat(),partition=acceptance)
            # The attempt files and their commitment are already published. Build and fsync
            # the final pointer, then require the actual pre-link time to remain on date.
            if publish_live_final(day_root/"final.json",final_receipt,day,clock):
                manifest.update(status="SEALED_DIAGNOSTIC",sealed_at=checked.isoformat(),partition=acceptance)
            else:
                publish_json(destination/"late_final_refused.json",
                             {"status":PARTIAL,"reason":"PHYSICAL_FINAL_PUBLICATION_AFTER_DEADLINE","observed_at":clock().isoformat()})
                manifest.update(status=PARTIAL,rank=None)
        else:
            if candidate:
                publish_json(destination/"late_final_refused.json",
                             {"status":PARTIAL,"reason":"FINAL_PUBLICATION_NOT_STARTED_BEFORE_DEADLINE",
                              "observed_at":checked.isoformat()})
            manifest.update(status=PARTIAL,rank=None)
        return manifest
    finally:
        if stage.is_dir():
            shutil.rmtree(stage)


def study_exclusion_summary(finals, results):
    complete_scope = all(date in finals for date in SIGNAL_DAYS)
    rates = {}
    for h in frozen.HORIZONS:
        records = [result["H"][str(h)]["exclusion_rate"] for result in results]
        fields = ("denominator_frozen_N","exclusive_union_N","unresolved_N")
        totals = [sum(record[field] for record in records) for field in fields]
        metric = labels.p_loss(*totals)
        rates[str(h)] = metric | {"study_denominator_known":complete_scope,"accepted_signal_days":len(results),
                                  "observed_subset_lower_bound":metric["confirmed_lower_bound"],
                                  "confirmed_lower_bound":metric["confirmed_lower_bound"] if complete_scope else None,
                                  "p":metric["p"] if complete_scope else None,
                                  "strictly_above_15pct_confirmed":
                                      complete_scope and metric["strictly_above_15pct_confirmed"]}
    return rates


def settlements(state, finals, instant):
    day_marks = {day:record["marks"] for day,(_,record) in finals.items()
                 if record is not None and record["marks"] is not None}
    closed = {day for day in SESSIONS if instant>cutoff(day,ABSOLUTE) or
              (day in finals and finals[day][0]["status"]=="SEALED_DIAGNOSTIC")}
    results = []
    for day,(decision,record) in finals.items():
        if decision["role"]!="SIGNAL" or decision["status"]!="SEALED_DIAGNOSTIC":
            continue
        result = labels.settle(day,SESSIONS,record["rank"],day_marks,closed)
        result.update({"schema":SCHEMA,"frozen_attempt_sha256":decision["attempt_sha256"],"guards":GUARDS})
        result["basis"] = {d.isoformat():final["attempt_sha256"] for d,(final,_) in sorted(finals.items())
                           if day<d and SESSIONS.index(d) <= SESSIONS.index(day)+1+max(frozen.HORIZONS)}
        receipt = frozen.digest(frozen.canonical(result))
        out = state/"days"/day.isoformat()/"settlements"/f"{receipt}.json"
        publish_json(out,result)
        results.append(result)
    rates = study_exclusion_summary(finals,results)
    if results:
        summary = {"schema":SCHEMA,"H":rates,"guards":GUARDS,"settled_signal_dates":[x["signal_date"] for x in results]}
        publish_json(state/"settlement_summary"/f"{frozen.digest(frozen.canonical(summary))}.json",summary)
    if rates["5"]["strictly_above_15pct_confirmed"]:
        return {"reason":"FROZEN_FIVE_SIGNAL_H5_EXCLUSION_RATE_STRICTLY_ABOVE_15_PERCENT","rate":rates["5"]}
    return None


def tick(state, guard, clock=now_hk, acquire=acquire_day):
    instant = clock()
    current = instant.date()
    guard()
    try:
        if current < SESSIONS[0]:
            return {"status":"BEFORE_NATURAL_WINDOW","local_hkt":instant.isoformat(),"network_calls":0}
        if (state/"STOP.json").exists():
            return {"status":"STOPPED","stop":unload(state/"STOP.json"),"network_calls":0}
        adjudicate(state,instant)
        finals = final_states(state)
        stop = stop_for_sources(finals) or settlements(state,finals,instant)
        if stop:
            outcome = stop | {"recorded_at":clock().isoformat(),"guards":GUARDS}
            publish_json(state/"STOP.json",outcome)
            return {"status":"STOPPED","stop":outcome,"network_calls":0}
        if not timely_window(instant) or current in finals:
            return {"status":"ADJUDICATED_OR_NO_OP","local_hkt":instant.isoformat(),"network_calls":0}
        role = "SIGNAL" if current in SIGNAL_DAYS else "PATH"
        watch = active_tickers(finals,current)
        if role=="PATH" and not watch:
            return {"status":"NO_ACTIVE_FROZEN_COHORT","date":current.isoformat(),"network_calls":0}
        reports = response_records(state/"days"/current.isoformat())
        if reports and instant <= cutoff(current,PREFERRED):
            return {"status":"AWAIT_LATE_RETRY","date":current.isoformat(),"network_calls":0}
        if len(reports)>=2:
            return {"status":"AWAIT_DEADLINE_ADJUDICATION","date":current.isoformat(),"network_calls":0}
        result = acquire(state,current,role,watch,guard,clock)
        fresh = final_states(state)
        stop = settlements(state,fresh,clock())
        if stop:
            publish_json(state/"STOP.json",stop | {"recorded_at":clock().isoformat(),"guards":GUARDS})
        return {"status":result["status"],"date":current.isoformat(),"role":role,"partition":result["partition"],
                "error_source_ids":sorted(result["errors"]),"network_calls":len(result["acquisitions"]),
                "N_TopK":None if result["rank"] is None else result["rank"]["N_TopK"],
                "Q5_score":None if result["rank"] is None else result["rank"]["Q5_score"],
                "stop":stop}
    finally:
        guard()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=["tick"])
    parser.add_argument("--state",type=Path,required=True)
    parser.add_argument("--path3-baseline",type=Path,required=True)
    parser.add_argument("--path3-baseline-sha256",required=True)
    args = parser.parse_args(argv)
    try:
        state = args.state.resolve(strict=True)
        require(state==STATE_ROOT and state.is_dir() and not args.state.is_symlink(),
                "runtime state must be the dedicated authorized run state directory")
        guard = Path3Guard(args.path3_baseline,args.path3_baseline_sha256)
        if now_hk().date() < SESSIONS[0]:
            print(json.dumps(tick(state,guard),ensure_ascii=False))
            return 0
        with (state/".lock").open("a+") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            result = tick(state,guard)
    except (IntegrityError,ValueError,OSError,KeyError,TypeError,IndexError) as exc:
        print(json.dumps({"status":"INTEGRITY_OR_UNSAFE_STOP","reason":str(exc),"guards":GUARDS},ensure_ascii=False))
        return 3
    print(json.dumps(result,ensure_ascii=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
