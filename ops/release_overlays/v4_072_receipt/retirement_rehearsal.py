"""Offline plan only. No file, service, network or process operations."""
from hashlib import sha256
import json
import re


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,159}", value) is not None


def validate_shape(manifest, stopped, observed):
    if not all(isinstance(d, dict) and identifier(d.get("batch")) and identifier(d.get("machine"))
               for d in (manifest, stopped, observed)):
        raise ValueError("invalid scope type")
    roles = manifest.get("roles")
    evidence = observed.get("members")
    halted = stopped.get("stopped")
    if (not isinstance(roles, dict) or not isinstance(evidence, dict)
            or not isinstance(halted, list) or not all(map(identifier, halted))):
        raise ValueError("invalid inventory")
    labels = set()
    for key, item in roles.items():
        if not identifier(key) or not isinstance(item, dict) or not isinstance(evidence.get(key), dict):
            raise ValueError("invalid role")
        if not all(identifier(item.get(k)) for k in ("domain", "label", "owner", "generation")):
            raise ValueError("invalid identity")
        label = item["domain"], item["label"]
        requires = item.get("requires")
        if (label in labels or not isinstance(requires, list) or not all(map(identifier, requires))
                or len(set(requires)) != len(requires)):
            raise ValueError("invalid topology")
        labels.add(label)


def restore_order(manifest, frozen_digest, stopped, observed):
    """Calculate which *previously running* members would be restored from the approved bundle."""
    validate_shape(manifest, stopped, observed)
    if (manifest.get("kind") != "retirement.rehearsal.v1" or not manifest.get("batch")
            or digest(manifest) != frozen_digest or not manifest.get("machine")):
        raise ValueError("manifest")
    if any(d.get("batch") != manifest["batch"] or d.get("machine") != manifest["machine"]
           or d.get("manifest_sha256") != frozen_digest for d in (stopped, observed)):
        raise ValueError("scope")
    roles = manifest["roles"]
    halted = stopped["stopped"]
    now = observed["members"]
    if (not roles or len(halted) != len(set(halted)) or set(roles) != set(now) or not set(halted) <= set(roles)
            or observed.get("exclusive") is not True or observed.get("window") is not True):
        raise ValueError("state")
    pending = set()
    for name, original in roles.items():
        current = now[name]
        if type(original.get("running")) is not bool or type(current.get("running")) is not bool:
            raise ValueError("unknown")
        if any(not original.get(k) or current.get(k) != original[k]
               for k in ("domain", "label", "owner", "config_sha256", "entry_sha256", "generation")):
            raise ValueError("drift")
        for k in ("config_sha256", "entry_sha256"):
            value = original[k]
            if not isinstance(value, str) or len(value) != 64 or not set(value) <= set("0123456789abcdef"):
                raise ValueError("digest")
        if not set(original["requires"]) <= roles.keys() or name in original["requires"]:
            raise ValueError("dependency")
        if name in halted and not original["running"]:
            raise ValueError("unexpected stop")
        if current["running"]:
            if current.get("healthy") is not True or not original["running"]:
                raise ValueError("unverified service")
        elif original["running"]:
            if name not in halted or current.get("listener_clear") is not True:
                raise ValueError("not safely stopped")
            pending.add(name)
    complete, order = set(), []
    while len(complete) < len(roles):
        ready = sorted(n for n in set(roles) - complete if set(roles[n]["requires"]) <= complete)
        if not ready:
            raise ValueError("dependency cycle")
        for n in ready:
            if roles[n]["running"] and not all(roles[r]["running"] for r in roles[n]["requires"]):
                raise ValueError("offline dependency")
            if n in pending:
                order.append(n)
            complete.add(n)
    return dict(mode="PLAN_ONLY", would_restore=order, real_actions=0)
