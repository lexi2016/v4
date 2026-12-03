"""Resolve only immutable Stage A original members admitted by a composite pin."""
from v4_core.composite_manifest import PublicationUnavailable
from v4_core.decoupled.wechat_archive import ArchiveError, SAFETY, SHA, WechatResearchArchive, canonical, digest


STAGE_A_SLOT = "wechat-stage-a"
STAGE_A_BINDING_SCHEMA = "v4.native_wechat_stage_a_binding.v1"
_MAX_BINDINGS = 64
_MAX_PINNED_RECORDS = 256
_FIELDS = {"schema", "trade_date", "source_archive_root_sha256", "records", *SAFETY}


def _sha(value):
    return isinstance(value, str) and SHA.fullmatch(value)


def open_stage_a_archive(index, snapshot):
    if snapshot is None:
        return None
    days = [key.split("/", 1)[0] for key in snapshot.references if key.endswith(f"/research/{STAGE_A_SLOT}")]
    if not days:
        return None
    if len(days) > _MAX_BINDINGS:
        raise ArchiveError("STAGE_A_BINDING_LIMIT", 503)
    origin = None
    records = {}
    for day in days:
        try:
            entry = index.native.read_pinned(snapshot, day, "research", STAGE_A_SLOT)
        except PublicationUnavailable as exc:
            raise ArchiveError("STAGE_A_BINDING_UNVERIFIED") from exc
        payload = entry.get("payload") if entry else None
        if (not isinstance(payload, dict) or set(payload) != _FIELDS
                or payload.get("schema") != STAGE_A_BINDING_SCHEMA or payload.get("trade_date") != day
                or any(payload.get(key) is not value for key, value in SAFETY.items())):
            raise ArchiveError("STAGE_A_BINDING_UNVERIFIED")
        source, members = payload.get("source_archive_root_sha256"), payload.get("records")
        if (not _sha(source) or (origin is not None and origin != source)
                or not isinstance(members, dict) or not members or len(members) > _MAX_PINNED_RECORDS
                or any(not _sha(key) or not _sha(value) or records.get(key, value) != value
                       for key, value in members.items())
                or digest(canonical(payload)) != entry.get("input_sha256")):
            raise ArchiveError("STAGE_A_BINDING_UNVERIFIED")
        records.update(members)
        if len(records) > _MAX_PINNED_RECORDS:
            raise ArchiveError("STAGE_A_BINDING_LIMIT", 503)
        origin = source
    root = index.data / "research" / "wechat_stage_a"
    return WechatResearchArchive(root / "archive", root / "index", pinned_records=records,
                                 source_archive_root_sha256=origin, publication_id=snapshot.publication_id)
