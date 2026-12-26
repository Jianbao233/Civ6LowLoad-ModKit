"""Bind new test evidence to the actual runtime and database, independent of today's install."""
import hashlib
import json
from pathlib import Path

import compat_data
import compat_runtime


def capture():
    report = compat_runtime.require_runtime()
    return dict(profile=report["profile"], fingerprint=report["fingerprint"], receipt=2)


def bind(fields, database_sha256):
    payload = {k: v for k, v in fields.items() if k != "binding"}
    payload["database_sha256"] = database_sha256
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def database(path, source=None, real_map=None):
    if real_map:
        import d_realmap
        d_realmap.check_database(real_map, source)
        d_realmap.check_database(real_map, path)
    data = compat_data.fingerprint(path, include_file=True)
    fields = {k: data[k] for k in ("digest", "schema", "ordered_types", "rules", "map_types")}
    fields["binding"] = bind(fields, data["file_sha256"])
    return fields


def verify(stamp, worker, db, real_map=None):
    """Never repair an old receipt from the current machine."""
    if stamp is None:
        if "compat_receipt.py" in worker.get("sources", {}):
            raise ValueError("Missing compatibility profile")
        return
    if not isinstance(stamp, dict) or stamp.get("receipt",1) not in (1,2) or not isinstance(db, dict):
        raise ValueError("Incomplete compatibility record")
    seen = {}
    for key, (rel, _, _) in compat_runtime.FILES.items():
        sha = (worker["extensions"]["hashes"].get("runtime/congress.lua") if key == "congress"
               else worker["hashes"].get(Path(rel).name))
        seen[key] = ("present", sha)
    encoded = json.dumps(seen, sort_keys=True, separators=(",", ":")).encode("ascii")
    if (stamp.get("profile") != compat_runtime.REFERENCE or hashlib.sha256(encoded).hexdigest() != stamp.get("fingerprint") or
            {k: pair[1] for k, pair in seen.items()} != compat_runtime.PROFILES.get(stamp.get("profile"))):
        raise ValueError("Runtime receipt differs from staged worker inputs")
    if not all(compat_data.valid_digest(db.get(k)) for k in ("digest", "schema", "ordered_types", "rules")):
        raise ValueError("Missing database fingerprints")
    if ("binding" in db or stamp.get("receipt") == 2) and db.get("binding") != bind(db, worker["hashes"]["DebugGameplay.sqlite"]):
        raise ValueError("Database receipt differs from the staged Gameplay input")
    if real_map and (not compat_data.valid_digest(db.get("map_types")) or db["map_types"] != real_map.get("map_types")):
        raise ValueError("Map and staged rules refer to different types")
