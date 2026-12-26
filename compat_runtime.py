"""Read-only identification of the complete XP2 runtime. No game code is loaded."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from types import MappingProxyType


HERE = Path(__file__).resolve().parent
REFERENCE = "steam-win64-xp2-1.0.12.74"
# Stable ID, install-relative name, affected contract, requalification step.
FILES = {
    "xp2": ("DLC/Expansion2/Binaries/Win64/GameCore_XP2_FinalRelease.dll",
            "native_abi", "Validate the host ABI, world restore, events and multiplayer turns."),
    "database": ("Base/Binaries/Win64Steam/DatabaseDLL_FinalRelease.dll",
                 "database_abi", "Verify snapshot loading, schema and SQL results."),
    "localization": ("Base/Binaries/Win64Steam/Localization_FinalRelease.dll",
                     "localization_abi", "Check localization loading and lookups with the matching ICU data."),
    "havokscript": ("Base/Binaries/Win64Steam/HavokScript_FinalRelease.dll",
                    "lua_abi", "Validate Lua bindings, callbacks and event arguments."),
    "icu": ("Base/Assets/Text/icudt56l.dat",
            "icu_data", "Check the data version and localized text with the matching library."),
    "congress": ("DLC/Expansion2/Scripts/WorldCongress.lua",
                 "gameplay_rules", "Recheck script dependencies and late-game turn progression."),
}
_SUPPORTED = MappingProxyType({
    "xp2": "4de40abf7c739f53c1f3f825863ace84dc220e5a42d87620e56fceaf3fbd4dc8",
    "database": "ee8cf0a3aae8a10c8fdcdd65f799f753a4de5bb2e34334a47cf5ba5118abded0",
    "localization": "d71bca9a9281a99d5735e091bdf16a74f5b8ae41dc9c232ec35563e2075a91e7",
    "havokscript": "2504cf1f249107594b579b04405a3315483fb0b09dbef90c55c3f44744af0494",
    "icu": "02cfa347cf8e80e3d9ca925a8c3371db9a125c53234f3e1c03fc0eae4705153f",
    "congress": "26a2eeac85f64a13aed985f9d11ae3ac26c51b6abe50f0e5a89ded63e439c032",
})
_registry = {}
PROFILES = MappingProxyType(_registry)


def register_profile(name, pins):
    """Add a known file set for diagnosis only. Registration cannot enable a new ABI."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", name) or name in PROFILES:
        raise ValueError("Invalid or duplicate profile name")
    pins = dict(pins)
    if (pins.keys() != FILES.keys() or
            any(not isinstance(h, str) or not re.fullmatch("[0-9a-f]{64}", h) for h in pins.values())):
        raise ValueError("A profile requires six complete SHA-256 values")
    if pins in PROFILES.values():
        raise ValueError("This runtime is already registered")
    _registry[name] = MappingProxyType(pins)


register_profile(REFERENCE, _SUPPORTED)


def _game_root():
    if __package__:
        from .installation import GAME
    else:
        from installation import GAME
    return GAME


def _signature(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def _read(root, relative):
    try:
        path = root
        for part in Path(relative).parts:
            path /= part
            st = path.lstat()
            if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return "unsafe", None
        if not stat.S_ISREG(st.st_mode):
            return "unreadable", None
        before = _signature(st)
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            after = _signature(os.fstat(stream.fileno()))
        if before != after or before != _signature(path.lstat()):
            return "unstable", None
        return "present", digest
    except FileNotFoundError:
        return "missing", None
    except (OSError, ValueError):
        return "unreadable", None


_ACTIONS = {
    "supported": "Runtime matched. Check the toolchain, archive and scenario separately.",
    "unapproved": "This build is identified but has no approved host. Keep native runs disabled.",
    "mixed": "Files span incompatible profiles. Verify the installation as a complete set.",
    "drift": "One or more inputs changed. Verify the installation and review affected contracts.",
    "unknown": "Unrecognized runtime. Request a reviewed profile for this complete build.",
    "configuration": "Select a valid local installation and check the local configuration.",
    "missing": "Check the selected game folder and Gathering Storm installation.",
    "unsafe": "Select a local installation with regular files and directories.",
    "unreadable": "Check file access and verify the installation.",
    "unstable": "Wait for game updates to finish, then repeat the check.",
}


def runtime_report(root=None):
    """Path-free diagnostics. Only an exact approved tuple permits native execution."""
    try:
        root = Path(_game_root() if root is None else root)
        if not root.is_absolute() or root.drive.startswith("\\"):
            root = None
    except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError, SyntaxError):
        root = None
    seen = {k: _read(root, path) if root else ("configuration", None)
            for k, (path, _, _) in FILES.items()}
    # Include missing states but exclude paths, registry order and approval status.
    encoded = json.dumps(seen, sort_keys=True, separators=(",", ":")).encode("ascii")
    scores = {name: sum(seen[k][1] == h for k, h in pins.items()) for name, pins in PROFILES.items()}
    nearest = max(scores, key=scores.get)
    profile = nearest if scores[nearest] == len(FILES) else None
    known = {k: any(pins[k] == sha for pins in PROFILES.values()) for k, (_, sha) in seen.items()}
    issue = next((s for s, _ in seen.values() if s != "present"), None)
    if issue:
        status = issue
    elif profile:
        status = "supported" if profile == REFERENCE and PROFILES[profile] == _SUPPORTED else "unapproved"
    elif all(known.values()):
        status = "mixed"
    else:
        status = "drift" if any(known.values()) else "unknown"
    ok = status == "supported"
    rows = []
    for k, (path, risk, review) in FILES.items():
        state, sha = seen[k]
        expected = PROFILES[nearest][k]
        if state == "present":
            state = "match" if sha == expected else "other_profile" if known[k] else "changed"
        rows.append({"id": k, "name": Path(path).name, "status": state, "sha256": sha,
                     "expected_sha256": expected, "risk": risk,
                     "action": _ACTIONS.get(state, "None" if state == "match" else review)})
    return {"schema": "xp2-runtime-v1", "ok": ok, "status": status, "profile": profile,
            "reference_profile": nearest, "fingerprint": hashlib.sha256(encoded).hexdigest(),
            "files": rows, "action": _ACTIONS[status],
            "capabilities": {"static_inspection": True, "xp2_runtime": ok}}


class RuntimeCompatibilityError(RuntimeError):
    def __init__(self, report):
        self.report = report
        affected = [row["id"] for row in report["files"] if row["status"] != "match"]
        super().__init__("XP2 runtime blocked (%s): %s %s" % (
            report["status"], ", ".join(affected) or report["profile"], report["action"]))


def require_runtime():
    report = runtime_report()
    if not report["ok"]:
        raise RuntimeCompatibilityError(report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Emit one path-free JSON report")
    args = parser.parse_args(argv)
    report = runtime_report()
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        print(report["status"], report["profile"] or "no exact profile", report["fingerprint"])
        print("Reference:", report["reference_profile"])
        for row in report["files"]:
            print(row["id"], row["status"], row["risk"], row["action"])
        print(report["action"])
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
