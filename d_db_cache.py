"""Private, content-addressed DebugGameplay overlays for d_project.stage."""

from contextlib import contextmanager
import errno
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time

import core_lab
import profiles


ROOT = Path(__file__).resolve().parent / "runs" / "d-db-cache"
DB = "DebugGameplay.sqlite"
# Extra guard for explicit opt-in. This is intentionally conservative, not a SQL parser.
VOLATILE = re.compile(
    rb"\b(random|randomblob|date|time|datetime|julianday|strftime|unixepoch|timediff|"
    rb"current_(time|date|timestamp)|pragma_database_list)\b", re.I)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def cache_key(plan, updates):
    mode = os.environ.get("LLQA_DB_CACHE", "auto")
    if mode == "0":
        return None, "disabled"
    if mode not in ("auto", "1"):
        raise ValueError("LLQA_DB_CACHE must be 0, 1 or auto")
    actions = [(name, hashlib.sha256(raw).hexdigest()) for name, raw in updates]
    if mode!="1":
        return None,"not-opted-in"
    if any(VOLATILE.search(raw) for name, raw in updates if name.lower().endswith(".sql")):
        return None,"volatile"
    code = [core_lab.file_sha(Path(__file__).with_name(name)) for name in ("d_project.py", "d_db_cache.py")]
    key = digest(dict(code=code, sqlite=sqlite3.sqlite_version, mod=plan["mod"],
                      manifest=plan["manifest"], source=plan["source"], actions=actions))
    return key, "opt-in"


def copy_verified(src, dest, sha):
    """Source already checked by d_session.archive. Always hash the fresh private copy."""
    if src.resolve(strict=True) != src or not src.is_file() or dest.exists():
        raise ValueError("Invalid overlay source or destination")
    shutil.copyfile(src, dest)
    if core_lab.file_sha(dest) != sha:
        raise ValueError("Changed overlay input " + src.name)


@contextmanager
def key_lock(key):
    """Only serialize equal keys. OS locks are released on worker termination."""
    path = ROOT / (key + ".lock")
    # Concurrent first users can create the directory while resolve(strict=False)
    # is walking a missing path on Windows. Resolve existing components strictly.
    if ROOT.parent.resolve(strict=True) != ROOT.parent:
        raise ValueError("Linked database cache parent")
    ROOT.mkdir(exist_ok=True)
    if ROOT.resolve(strict=True) != ROOT or (os.path.lexists(path) and path.resolve(strict=True) != path):
        raise ValueError("Linked database cache path")
    with path.open("a+b") as f:
        f.seek(0)
        deadline = time.monotonic() + 15
        while True:
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError("Database cache lock timeout")
                time.sleep(.05)
        try:
            yield
        finally:
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def restore(key, dest, updates):
    source = ROOT / (key + ".sqlite")
    receipt = ROOT / (key + ".json")
    if not source.exists() and not receipt.exists():
        return None, "miss"
    if receipt.resolve() != receipt or source.resolve() != source:
        raise ValueError("Linked database cache entry")
    try:
        meta = json.loads(receipt.read_bytes())
        seal = meta.pop("seal")
        changes = meta["changes"]
        if (meta["key"] != key or seal != digest(meta) or
                source.stat().st_size != meta["bytes"] or
                set(changes) != {name for name, _ in updates} or
                not all(type(v) is int and v >= 0 for v in changes.values())):
            return None, "rebuilt"
        copy_verified(source, dest, meta["sha256"])
        return changes, "hit"
    except (KeyError, TypeError, ValueError, AttributeError, OSError):
        dest.unlink(missing_ok=True)
        return None, "rebuilt"


def publish(key, dest, changes):
    # Publish metadata last. An interrupted writer leaves at worst an invalid pair.
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".write-") as name:
        staged = Path(name) / DB
        sha = core_lab.file_sha(dest)
        copy_verified(dest, staged, sha)
        meta = dict(key=key, changes=changes, bytes=staged.stat().st_size, sha256=sha)
        os.replace(staged, ROOT / (key + ".sqlite"))
        profiles.record(ROOT / (key + ".json"), dict(meta, seal=digest(meta)))


def materialize(plan, updates, dest, build):
    """build() materializes and validates a new DB or raises. Never cache failures."""
    started = time.perf_counter()
    key, policy = cache_key(plan, updates)
    if key and shutil.disk_usage(ROOT.parent).free < 512 * 1024**2:
        key, policy = None, "low-space"
    if key is None:
        changes, status = build(), "bypass"
    else:
        with key_lock(key):
            changes, status = restore(key, dest, updates)
            if changes is None:
                changes = build()
                publish(key, dest, changes)
    return changes, dict(status=status, policy=policy, key=key,
                         elapsed_ms=round((time.perf_counter() - started) * 1000, 2))
