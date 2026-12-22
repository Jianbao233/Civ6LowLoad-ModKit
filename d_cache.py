"""Content-addressed MSVC outputs for local D workers. Never run a cached file in place."""
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager

HERE = Path(__file__).resolve().parent
CACHE = HERE / "runs/d-build-cache"
_guard = threading.Lock()
_receipt = None
_events = []


def receipts(path):
    """Select an optional per-process evidence file before the first build."""
    global _receipt
    with _guard:
        _receipt = Path(path) if path else None
        _events.clear()


def _write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(json.dumps(data, indent=2).encode("ascii"))
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _record(event):
    with _guard:
        if _receipt:
            _events.append(event)
            _write(_receipt, {"builds": _events})


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def fingerprint(cmd, folder, libs):
    """Hash each translation unit after preprocessing and the linker's fixed inputs."""
    compiler = Path(cmd[0])
    sources = [Path(a) for a in cmd if a.lower().endswith(".cpp")]
    args = [a for a in cmd[:cmd.index("/link")] if not a.lower().endswith((".lib", ".cpp"))
            and not a.startswith("/Fe:")]
    preprocessed = []
    for source in sources:
        result = subprocess.run([*args, "/EP", str(source)], cwd=folder, capture_output=True,
                                timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise RuntimeError(result.stderr.decode("mbcs", errors="replace")[-1500:])
        preprocessed.append(hashlib.sha256(result.stdout).hexdigest())
    files = {str(x): digest(x) for x in sources}
    files.update({name: digest(compiler.parent / name)
                  for name in ("cl.exe", "c1xx.dll", "c2.dll", "link.exe")})
    for path in HERE.glob("core_*"):
        if path.suffix in (".inl", ".h"):
            files[path.name] = digest(path)
    if "/I" + str(folder) in cmd:
        for path in folder.rglob("*"):
            if path.suffix.lower() in (".h", ".inl", ".cpp", ".hpp"):
                files["scratch/" + str(path.relative_to(folder))] = digest(path)
    # MSVC /MT default libraries, XP2 pragma imports and all explicit linker inputs.
    names = set("libcmt.lib libcpmt.lib libvcruntime.lib libucrt.lib oldnames.lib uuid.lib "
                "ws2_32.lib bcrypt.lib".split())
    names.update(a for a in cmd if a.lower().endswith(".lib"))
    for name in names:
        path = next((p / name for p in (folder, *libs) if (p / name).is_file()), None)
        if not path:
            raise FileNotFoundError(name)
        files["lib/" + name] = digest(path)
    payload = {"schema": 1, "cmd": ["/I<scratch>" if a == "/I" + str(folder) else a for a in cmd],
               "files": files, "preprocessed": preprocessed}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


@contextmanager
def locked(path):
    deadline = time.monotonic() + 125
    with path.open("a+b") as stream:
        stream.seek(0)
        while True:
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("D build lock timeout")
                time.sleep(.08)
        try:
            yield
        finally:
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def _copy(src, dest, expected):
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
        stage = Path(tmp.name)
    try:
        shutil.copyfile(src, stage)
        if digest(stage) != expected:
            raise ValueError("D binary changed during copy")
        os.replace(stage, dest)
    finally:
        stage.unlink(missing_ok=True)


def _safe(path):
    if path.resolve(strict=True) != path.absolute():
        raise ValueError("D build cache must not traverse links")


def build(target, key_fn, compile_fn):
    """Return a private copy. The manifest is committed last, under a cross-process lock."""
    started = time.perf_counter()
    event = {"output": target.name, "status": "failed", "wait_s": 0, "compile_s": 0}

    def fresh():
        start = time.perf_counter()
        compile_fn()
        event["compile_s"] = round(time.perf_counter() - start, 4)
        if target.stat().st_size == 0:
            raise ValueError("Empty compiler output")
        return digest(target)

    try:
        if os.environ.get("LLQA_BUILD_CACHE") == "0" or any(
                os.environ.get(k) for k in ("CL", "_CL_", "LINK", "_LINK_", "LIB", "INCLUDE")):
            event.update(sha256=fresh(), status="disabled")
            return target
        key = key_fn()
        event["key"] = key
        directory = CACHE / key
        binary, manifest, lock = directory / target.name, directory / "manifest.json", directory / "build.lock"
        if len(key)!=64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("Invalid D build cache key")
        # Do not resolve a half-created file tree. Windows can give different
        # answers for a missing path as another process creates the parent.
        _safe(CACHE.parent.parent)
        for path in (CACHE.parent, CACHE, directory):
            path.mkdir(exist_ok=True)
            _safe(path)
        if os.path.lexists(lock):
            _safe(lock)
        start = time.perf_counter()
        with locked(lock):
            for path in (lock,binary,manifest):
                if os.path.lexists(path):
                    _safe(path)
            event["wait_s"] = round(time.perf_counter() - start, 4)
            if event["wait_s"] >= .05 and key_fn() != key:
                raise RuntimeError("D build inputs changed while waiting")
            status = "rebuilt" if manifest.exists() or binary.exists() else "miss"
            if binary.is_file() and manifest.is_file():
                try:
                    meta = json.loads(manifest.read_bytes())
                except (UnicodeError, ValueError):
                    meta = {}
                if isinstance(meta, dict) and meta.get("key") == key and meta.get("output") == target.name and (
                        meta.get("size") == binary.stat().st_size > 0 and meta.get("sha256") == digest(binary)):
                    _copy(binary, target, meta["sha256"])
                    event.update(status="hit", sha256=meta["sha256"])
                    return target
            sha = fresh()
            if key_fn() != key:
                raise RuntimeError("D build inputs changed during compilation")
            _copy(target, binary, sha)
            _write(manifest, {"key": key, "output": target.name, "size": target.stat().st_size, "sha256": sha})
            event.update(status=status, sha256=sha)
            return target
    finally:
        event["elapsed_s"] = round(time.perf_counter() - started, 4)
        _record(event)
