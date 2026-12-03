"""Instrument the pinned local daily Reader at its actual payload decoders."""
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import sys
from types import FunctionType, SimpleNamespace

from research.qgqm_act105 import local_daily


class OpenFence:
    """Fail before opening any non-manifest file in the replay stage."""

    def __init__(self, read_paths, output_paths):
        self.read_paths = {str(path): group for path, group in read_paths.items()}
        self.output_paths = {str(path) for path in output_paths}
        self.opened_paths = Counter()
        self.denied_probe = 0
        self.unexpected_denied = 0
        self.probe = None
        sys.addaudithook(self.hook)

    def hook(self, event, args):
        if event in ("socket.__new__", "socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system"):
            raise PermissionError("REPLAY_EXTERNAL_ACTIVITY_DENIED")
        if event != "open":
            return
        raw_path, mode, flags = args
        if not isinstance(raw_path, (str, bytes, os.PathLike)):
            raise PermissionError("REPLAY_UNBOUND_OPEN_FD")
        path = os.path.abspath(os.fsdecode(raw_path))
        write = flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
        allowed = self.output_paths if write else self.read_paths
        if path not in allowed or os.path.realpath(path) != path:
            if path == self.probe:
                self.denied_probe += 1
            else:
                self.unexpected_denied += 1
            raise PermissionError("REPLAY_PATH_NOT_ALLOWLISTED")
        self.opened_paths[path] += 1

    def add_inputs(self, assets):
        self.read_paths.update({str(path): group for path, group in assets.items()})

    def verify_probe(self, filename):
        self.probe = str(filename)
        try:
            filename.read_bytes()
        except PermissionError as error:
            if str(error) != "REPLAY_PATH_NOT_ALLOWLISTED":
                raise
        else:
            raise AssertionError("unauthorized path reached the filesystem")
        finally:
            self.probe = None
        if self.denied_probe != 1 or self.unexpected_denied:
            raise AssertionError("open fence probe count mismatch")

    def ledger(self):
        access_counts = Counter()
        for path, count in self.opened_paths.items():
            if path in self.read_paths:
                access_counts[self.read_paths[path]] += count
        paths = tuple(sorted(path for path in self.opened_paths if path in self.read_paths))
        return {
            "allowlisted_read_paths": len(self.read_paths),
            "opened_distinct_read_paths": len(paths),
            "opened_read_path_sha256": sha256("\n".join(paths).encode()).hexdigest(),
            "file_open_events_by_input_class": dict(access_counts),
            "unexpected_open_attempts_denied": self.unexpected_denied,
            "intentional_negative_probe_denied_before_open": self.denied_probe,
            "outside_allowlist_successful_opens": len(set(paths) - self.read_paths.keys()),
            "minute_read": sum(v for k, v in access_counts.items() if k == "minute"),
        }


class DecodeFence:
    """Count actual parsed numeric bytes, including any disallowed decode reaching the gate."""
    def __init__(self, dates, member_names):
        self.allowed_days = frozenset(local_daily.packed_day_index(dates))
        self.cutoff_header = dates[-1].encode()
        self.packed_cutoff = int(dates[-1].replace("-", "")).to_bytes(4, "little")
        self.member_names = frozenset(member_names)
        self.opened_members = set()
        self.counters = Counter()
        self.inflight_tdxf = local_daily.DAY_FIELDS
        self.payload_size = local_daily.DAY_FIELDS.size
        self.zip_owner = local_daily.ZipFile
        self.raw_records = local_daily.raw_day_records
        self.rehab_prefix = local_daily.rehab_prefix

    def unpack_from(self, raw, payload_start):
        day_header = raw[payload_start - 4:payload_start]
        if day_header not in self.allowed_days:
            self.counters["forbidden_numeric_decodes_blocked"] += 1
            raise PermissionError("TDX_DATE_GATE_REJECTED_BEFORE_NUMERIC_UNPACK")
        result = self.inflight_tdxf.unpack_from(raw, payload_start)
        self.counters["trusted_daily_numeric_bytes"] += self.payload_size
        self.counters["daily_payload_values_unpacked"] += len(result)
        if int.from_bytes(day_header, "little") > int.from_bytes(self.packed_cutoff, "little"):
            self.counters["post_2023_dynamic_feature_decoded_bytes"] += self.payload_size
            raise AssertionError("AFTER_CUTOFF_NUMERIC_DECODE")
        return result

    def loads_factor(self, raw):
        headers = local_daily.EX_DATE.findall(raw)
        if len(headers) != 1 or headers[0] > self.cutoff_header:
            self.counters["forbidden_numeric_decodes_blocked"] += 1
            raise PermissionError("HFQ_DATE_GATE_REJECTED_BEFORE_JSON_LOADS")
        result = json.loads(raw)
        self.counters["historic_hfq_factor_json_bytes"] += len(raw)
        self.counters["historic_hfq_factor_rows_decoded"] += 1
        if result["ex_div_date"].encode() > self.cutoff_header:
            self.counters["post_2023_dynamic_feature_decoded_bytes"] += len(raw)
            raise AssertionError("AFTER_CUTOFF_NUMERIC_DECODE")
        return result

    def probe(self):
        pre, later = struct.pack("<I", 20231229), struct.pack("<I", 20240102)
        payload = bytes(self.payload_size + 4)
        signed, skipped = pre + payload, later + payload
        ledger = Counter()
        with self.installed():
            read = local_daily.raw_day_records(signed + skipped, {pre: 0}, ledger)
            if tuple(read) != (0,) or ledger["predecode_noncalendar_records_skipped"] != 1:
                raise AssertionError("packed day probe")
            try:
                self.unpack_from(skipped, 4)
            except PermissionError as err:
                if str(err) != "TDX_DATE_GATE_REJECTED_BEFORE_NUMERIC_UNPACK":
                    raise
            else:
                raise AssertionError("forbidden packed payload unpacked")
            try:
                self.loads_factor(b'{"ex_div_date":"2024-01-02","backward_adj_factorA":7}')
            except PermissionError as err:
                if str(err) != "HFQ_DATE_GATE_REJECTED_BEFORE_JSON_LOADS":
                    raise
            else:
                raise AssertionError("forbidden factor JSON decode")
        if self.counters["forbidden_numeric_decodes_blocked"] != 2 or self.counters["post_2023_dynamic_feature_decoded_bytes"]:
            raise AssertionError("synthetic decode fence counters")
        result = dict(self.counters)
        self.counters.clear()
        return result

    @contextmanager
    def installed(self):
        fence = self

        class SignedZip(self.zip_owner):
            def open(self, name, mode="r", pwd=None, *, force_zip64=False):
                filename = name if isinstance(name, str) else name.filename
                identity = filename.replace("\\", "/").lower()
                if mode != "r" or identity not in fence.member_names or identity in fence.opened_members:
                    fence.counters["forbidden_or_duplicate_zip_payload_attempts"] += 1
                    raise PermissionError("ZIP_MEMBER_NOT_SINGLE_READ_ALLOWLISTED")
                reference = super().open(name, mode, pwd, force_zip64=force_zip64)
                fence.opened_members.add(identity)
                return reference

        record_globals = dict(self.raw_records.__globals__, DAY_FIELDS=self)
        factor_globals = dict(self.rehab_prefix.__globals__, json=SimpleNamespace(loads=self.loads_factor))
        local_daily.raw_day_records = FunctionType(self.raw_records.__code__, record_globals)
        local_daily.rehab_prefix = FunctionType(self.rehab_prefix.__code__, factor_globals)
        local_daily.ZipFile = SignedZip
        try:
            yield
        finally:
            local_daily.raw_day_records = self.raw_records
            local_daily.rehab_prefix = self.rehab_prefix
            local_daily.ZipFile = self.zip_owner

    def ledger(self, reader_audit, file_audit, synthetic_probe):
        if self.opened_members != self.member_names or self.counters["forbidden_numeric_decodes_blocked"]:
            raise AssertionError("reader decode scope mismatch")
        if self.counters["trusted_daily_numeric_bytes"] != reader_audit["daily_numeric_records_decoded"] * self.payload_size:
            raise AssertionError("decoder bytes failed to reconcile with reader")
        if self.counters["post_2023_dynamic_feature_decoded_bytes"] or file_audit["minute_read"]:
            raise AssertionError("safety boundary failed")
        return {
            **dict(self.counters),
            "post_2023_dynamic_feature_decoded_bytes": self.counters["post_2023_dynamic_feature_decoded_bytes"],
            "strict_2024_plus_zero_decode_pass": (self.counters["post_2023_dynamic_feature_decoded_bytes"] == 0
                                                  and file_audit["unexpected_open_attempts_denied"] == 0),
            "minute_read": file_audit["minute_read"],
            "daily_numeric_records_decoded": reader_audit["daily_numeric_records_decoded"],
            "tdx_noncalendar_headers_skipped_before_payload_decode": reader_audit["predecode_noncalendar_records_skipped"],
            "hfq_later_rows_skipped_before_json_loads": reader_audit["rehab_later_rows_skipped_before_value_decode"],
            "zip_payloads_opened": len(self.opened_members),
            "zip_payload_names_sha256": sha256("\n".join(sorted(self.opened_members)).encode()).hexdigest(),
            "synthetic_decoder_negative_probe": synthetic_probe,
            "real_file_open_ledger": file_audit,
            "definition": ("Numeric bytes count the actual TDX unpack struct size; factor bytes count actual JSON leaves "
                           "decoded only after their raw date token passes. Container/member verification and decompression "
                           "generate raw bytes and date headers; they do not unpack sealed numeric field values."),
        }
