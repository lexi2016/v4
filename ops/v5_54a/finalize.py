"""Bind successful Drive uploads into the isolated manifest exactly once."""

from argparse import ArgumentParser
from datetime import datetime, timedelta
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "v5_54a"

from .contract import (
    DRAFT, DRIVE_ID, MANIFEST, PROJECTION, PROJECTION_LIMIT, decode, descriptor, encode, require, sha256, validate_bytes,
)


def finalize(folder, draft_sha256, uploaded):
    path = folder / MANIFEST
    require(not path.exists(), "IMMUTABLE_MANIFEST_EXISTS")
    raw = (folder / DRAFT).read_bytes()
    require(sha256(raw) == draft_sha256, "MANIFEST_DRAFT_SHA256")
    manifest = decode(raw)
    # Validate the exact candidate and successful upload bindings before its one-time write.
    asof = datetime.fromisoformat(manifest["T"])
    request = {key: manifest[key] for key in ("version", "D", "O", "T", "generation")}
    request["expires_at"] = asof + timedelta(hours=1)
    validate_bytes(folder, raw, draft_sha256, request, asof, preupload=True)
    entries = [manifest["five_day_file"], *manifest["parts"]]
    require(manifest["five_day_file"]["path"] == PROJECTION, "PROJECTION_IDENTITY")
    projection = (folder / PROJECTION).read_bytes()
    require(0 < len(projection) <= PROJECTION_LIMIT, "PROJECTION_BYTE_LIMIT")
    require(all(manifest["five_day_file"].get(key) == value
                for key, value in descriptor(projection).items()), "PROJECTION_DIGEST")
    require(isinstance(uploaded, dict) and set(uploaded) == {entry["path"] for entry in entries}, "UPLOAD_MAP_SCOPE")
    ids = []
    for entry in entries:
        receipt = uploaded[entry["path"]]
        require(isinstance(receipt, dict) and receipt.get("bytes") == entry["bytes"]
                and receipt.get("sha256") == entry["sha256"], "UPLOAD_RECEIPT_BINDING")
        file_id = receipt.get("drive_id")
        require(isinstance(file_id, str) and DRIVE_ID.fullmatch(file_id), "INVALID_DRIVE_BINDING")
        ids.append(file_id)
        entry["drive_id"] = file_id
    require(len(ids) == len(set(ids)), "DUPLICATE_DRIVE_BINDING")
    final = encode(manifest)
    info = descriptor(final)
    validate_bytes(folder, final, info["sha256"], request, asof)
    with path.open("xb") as stream:
        stream.write(final)
    return {"path": str(path), **info}


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--draft-sha256", required=True)
    parser.add_argument("--upload-map", required=True, type=Path)
    args = parser.parse_args()
    print(encode(finalize(args.output.resolve(), args.draft_sha256, decode(args.upload_map.read_bytes()))).decode(), end="")
