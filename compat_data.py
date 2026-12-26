"""Read-only fingerprints of trusted, offline Gameplay snapshots. No game code runs."""
import argparse
from contextlib import contextmanager, closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys


FORMAT = "gameplay-fingerprint-v1"
# Imported XP2 tiles only encode these zero-based prefixes. New rows beyond
# them cannot change the interpretation of any supported tile.
MAP = {"Terrains": ("TerrainType", 17), "Features": ("FeatureType", 40),
       "Resources": ("ResourceType", 53)}
RULES = {
    "Types": ("Type", "Hash", "Kind"),
    "GlobalParameters": ("Name", "Value"),
    "Terrains": ("TerrainType", "Hills", "Water", "Mountain", "Impassable", "MovementCost", "Appeal"),
    "Features": ("FeatureType", "Tiles", "Impassable", "NaturalWonder", "MovementChange", "Appeal"),
    "Resources": ("ResourceType", "ResourceClassType", "PrereqTech", "PrereqCivic", "Happiness"),
    "Technologies": ("TechnologyType", "Cost", "EraType", "Repeatable"),
    "Civics": ("CivicType", "Cost", "EraType", "Repeatable"),
    "TechnologyPrereqs": ("Technology", "PrereqTech"),
    "CivicPrereqs": ("Civic", "PrereqCivic"),
    "Units": ("UnitType", "Cost", "BaseMoves", "Combat", "RangedCombat", "Domain", "PrereqTech", "PrereqCivic"),
    "Buildings": ("BuildingType", "Cost", "PrereqDistrict", "PrereqTech", "PrereqCivic"),
    "Districts": ("DistrictType", "Cost", "PrereqTech", "PrereqCivic"),
    "Improvements": ("ImprovementType", "Buildable", "PrereqTech", "PrereqCivic"),
    "GameSpeeds": ("GameSpeedType", "CostMultiplier"),
    "Modifiers": ("ModifierId", "ModifierType", "OwnerRequirementSetId", "SubjectRequirementSetId"),
    "ModifierArguments": ("ModifierId", "Name", "Value"),
    **{f"{table}_YieldChanges": (key, "YieldType", "YieldChange")
       for table, key in (("Terrain", "TerrainType"), ("Feature", "FeatureType"),
                          ("Resource", "ResourceType"), ("Building", "BuildingType"))},
}
LAYERS = ("schema", "ordered_types", "rules")


def _digest(data):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False,
                     default=lambda v: {"blob": v.hex()}).encode()
    return hashlib.sha256(raw).hexdigest()


def valid_digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


@contextmanager
def _offline(path):
    source = Path(path)
    candidate = Path(os.path.abspath(source))
    if candidate.drive.startswith("\\\\"):
        raise ValueError("Use a local Gameplay snapshot")
    path = source.resolve(strict=True)
    if not path.is_file() or path != candidate:
        raise ValueError("Use a local, unlinked Gameplay snapshot")
    def check():
        if any(Path(str(path) + s).exists() for s in ("-wal", "-shm", "-journal")):
            raise ValueError("SQLite sidecar present; close the writer and use an offline copy")
        stat = path.stat()
        return stat.st_ino, stat.st_mtime_ns, stat.st_size
    before = check()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        yield db
    if check() != before:
        raise ValueError("Database changed during fingerprinting")


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def _columns(db, name):
    return list(db.execute("PRAGMA table_info(" + _quote(name) + ")"))


def _ordered(db, name, cols, limit=None):
    # Use exactly the dense index order projected by core_info._emit.
    # Filtering Features *before* enumerate would also shift multi-plot IDs.
    columns = ",".join(map(_quote, cols))
    query = f"SELECT {columns} FROM {_quote(name)} AS r ORDER BY r.rowid"
    if limit is None:
        return list(db.execute(query))
    return list(db.execute(query + " LIMIT ?", (limit,)))


def _layout(db):
    layers, lengths, counts = {}, {}, {}
    for name, (key, limit) in MAP.items():
        obj = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        if not obj or "VIRTUAL TABLE" in obj[0].upper():
            raise ValueError(f"Missing physical map table {name}")
        cols = {c[1] for c in _columns(db, name)}
        fields = [key, "Tiles"] if name == "Features" else [key]
        if not set(fields) <= cols or "rowid" in {c.casefold() for c in cols}:
            raise ValueError(f"Invalid map columns in {name}")
        rows = _ordered(db, name, fields, limit)
        if not rows or not all(isinstance(r[0], str) and r[0] for r in rows) or len({r[0] for r in rows}) != len(rows):
            raise ValueError(f"Empty or ambiguous map types in {name}")
        if name == "Features":
            for i, (_, size) in enumerate(rows):
                if type(size) is not int or size < 1:
                    raise ValueError("Invalid Features.Tiles")
                if size > 1:
                    lengths[i] = size
        layers[name] = _digest(rows)
        counts[name] = len(rows)
    return dict(map_types=_digest(layers), lengths=lengths, counts=counts)


def map_layout(path):
    """The encodable type order, including plot multiplicity, without any row data."""
    try:
        with _offline(path) as db:
            return _layout(db)
    except sqlite3.Error as exc:
        raise ValueError("Unreadable Gameplay map tables or row order") from exc


def _summaries(tables):
    return {k: _digest({name: rec[k] for name, rec in tables.items() if k in rec}) for k in LAYERS}


def fingerprint(gameplay_path, *, include_file=False):
    """Portable fingerprints, optionally tied to an exact offline database."""
    return _fingerprint(gameplay_path, include_file=include_file)


def _fingerprint(gameplay_path, *, include_file):
    """Take both observations inside the same offline file stability check."""
    with _offline(gameplay_path) as db:
        objects, tables = {}, {}
        for name, kind, sql in db.execute(
                "SELECT tbl_name,type,sql FROM sqlite_master WHERE tbl_name NOT GLOB 'sqlite_*' "
                "ORDER BY tbl_name,type,name"):
            objects.setdefault(name, []).append((kind, sql))
        if not objects:
            raise ValueError("Empty Gameplay schema")
        for name, entries in objects.items():
            rec = tables[name] = {"schema": _digest(entries)}
            if not any(kind == "table" and "VIRTUAL TABLE" not in sql.upper() for kind, sql in entries):
                continue
            info = _columns(db, name)
            cols = {c[1] for c in info}
            primary = [c[1] for c in info if c[5]]
            key = MAP[name][0] if name in MAP else (
                primary[0] if len(primary) == 1 and primary[0].endswith("Type") else None)
            if key in cols and "rowid" not in {c.casefold() for c in cols}:
                try:
                    rows = _ordered(db, name, [key])
                except sqlite3.OperationalError as exc:
                    if "no such column: r.rowid" not in str(exc).lower():
                        raise
                    # A WITHOUT ROWID migration loses the previously known order.
                else:
                    rec["ordered_types"] = _digest(rows)
                    rec["count"] = len(rows)
            if name in RULES:
                fields = [col for col in RULES[name] if col in cols]
                if fields:
                    query = f"SELECT {','.join(map(_quote, fields))} FROM {_quote(name)}"
                    # Compare gameplay values independent of changes to the type order.
                    rec["rules"] = _digest([fields, sorted(_digest(r) for r in db.execute(query))])
        try:
            mapped = _layout(db)["map_types"]
        except (ValueError, sqlite3.OperationalError):
            # A missing map column is itself a useful schema diff. Imports use
            # map_layout directly, where the same condition is a hard failure.
            mapped = None
        if include_file:
            with Path(gameplay_path).open("rb") as stream:
                file_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    report = dict(format=FORMAT, tables=tables, map_types=mapped, **_summaries(tables))
    report["digest"] = _digest(report)
    # Preserve the semantic digest across the CLI and embedded API. Different
    # SQLite page layouts may change the file even when the rules do not.
    if include_file:
        report.update(file_sha256=file_sha, file_binding=_digest([report["digest"], file_sha]))
    return report


def _validate(obj):
    if not isinstance(obj, dict) or obj.get("format") != FORMAT or "map_types" not in obj:
        raise ValueError("Unknown fingerprint format")
    tables = obj.get("tables")
    if not isinstance(tables, dict) or not tables:
        raise ValueError("Missing schema fingerprints")
    for rec in tables.values():
        if not isinstance(rec, dict) or "schema" not in rec or set(rec) - {*LAYERS, "count"}:
            raise ValueError("Invalid table fingerprint")
        if any(k in rec and not valid_digest(rec[k]) for k in LAYERS):
            raise ValueError("Invalid digest")
        if "count" in rec and (type(rec["count"]) is not int or rec["count"] < 0):
            raise ValueError("Invalid row count")
    if obj["map_types"] is not None and not valid_digest(obj["map_types"]):
        raise ValueError("Invalid map digest")
    if any(obj.get(k) != v for k, v in _summaries(tables).items()):
        raise ValueError("Inconsistent fingerprint summary")
    if obj.get("digest") != _digest({k: v for k, v in obj.items()
                                     if k not in ("digest", "file_sha256", "file_binding")}):
        raise ValueError("Fingerprint report damaged")
    if "file_sha256" in obj or "file_binding" in obj:
        if not valid_digest(obj.get("file_sha256")) or obj.get("file_binding") != _digest(
                [obj["digest"], obj["file_sha256"]]):
            raise ValueError("File fingerprint damaged")


def compare(before, after):
    """Classify differences. Result contains table names, never rows or paths."""
    for report in (before, after):
        _validate(report)
    a, b = before["tables"], after["tables"]
    names = sorted(a.keys() | b.keys())
    diff = {k: [n for n in names if a.get(n, {}).get(k) != b.get(n, {}).get(k)] for k in LAYERS}
    changed = before["map_types"] != after["map_types"]
    return dict(changed=changed or any(diff.values()), map_types_changed=changed,
                map_compatible=not changed and before["map_types"] is not None,
                added=sorted(b.keys()-a.keys()), removed=sorted(a.keys()-b.keys()), **diff)


def _read(path, *, include_file):
    if path.suffix.lower() != ".json":
        return _fingerprint(path, include_file=include_file)
    if path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Fingerprint report too large")
    return json.loads(path.read_bytes())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    fp = sub.add_parser("fingerprint")
    fp.add_argument("database", type=Path)
    fp.add_argument("--out", type=Path, help="Write a new JSON file; never overwrite a baseline")
    diff = sub.add_parser("diff")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    diff.add_argument("--semantic-only", action="store_true",
                      help="Compare only the selected schema, type order and rules. Skip byte identity.")
    args = parser.parse_args(argv)
    try:
        if args.action == "diff":
            left = _read(args.before, include_file=not args.semantic_only)
            right = _read(args.after, include_file=not args.semantic_only)
            result = compare(left, right)
            result.update(semantic_changed=result["changed"], file_changed=None)
            if args.semantic_only:
                result["file_status"] = "skipped"
            elif "file_sha256" not in left or "file_sha256" not in right:
                result["file_status"] = "unknown"
                result["changed"] = True if result["semantic_changed"] else None
            else:
                result["file_changed"] = left["file_sha256"] != right["file_sha256"]
                result["file_status"] = "different" if result["file_changed"] else "same"
                result["changed"] = result["semantic_changed"] or result["file_changed"]
            print(json.dumps(result, sort_keys=True))
            return 2 if result["changed"] is None else int(result["changed"])
        data = _fingerprint(args.database, include_file=True)
        if args.out:
            if args.out.suffix.lower() != ".json":
                raise ValueError("Use a .json output filename")
            with args.out.open("x", encoding="utf-8") as stream:
                json.dump(data, stream, sort_keys=True, indent=2)
            data = {k: v for k, v in data.items() if k != "tables"}
        print(json.dumps(data, sort_keys=True))
        return 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        message = type(exc).__name__ if isinstance(exc, OSError) else str(exc)
        print(json.dumps({"error": message}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
