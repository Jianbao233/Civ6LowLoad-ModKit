"""Inspect, seal or recheck a trusted PC XP2 single-player preview save. Never starts a game."""
from contextlib import closing
import argparse
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile

import core_lab
import core_lab_save
import core_play


ROOT = Path(__file__).resolve().parent / "runs"
SAVE = "Single.Civ6Save"
DBS = (*core_lab.TABLES, core_play.LOCALIZATION)
MAX_DB = 512 << 20
SCHEMA = "xp2-single-preview-v1"
ORIGINS = ("same-session-declared", "compatibility-only")


def checked(path, *, directory=False, limit=core_lab_save.MAX_FILE):
    """Reject Windows junctions at any level and non-regular or oversized inputs."""
    path = Path(path)
    if ".." in path.parts:
        # Normalise common relative paths, but don't traverse a link before '..'.
        if path.resolve(strict=True) != Path(os.path.abspath(path)).resolve(strict=True):
            raise ValueError("Ambiguous parent traversal")
    path = Path(os.path.abspath(path))
    if path.drive.startswith("\\\\") or ":" in path.as_posix()[len(path.drive):]:
        raise ValueError("Use local regular files")
    for entry in (*reversed(path.parents), path):
        info = entry.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
            raise ValueError("Reparse points are not supported")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Expected directory")
    elif not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
        raise ValueError("Expected a bounded regular file")
    return path.resolve(strict=True)


def fingerprint(path):
    db = path.name in DBS
    path = checked(path, limit=MAX_DB if db else core_lab_save.MAX_FILE)
    if db and any(os.path.lexists(str(path) + ext) for ext in ("-wal", "-shm", "-journal")):
        raise ValueError(f"Unsealed SQLite database {path.name}")
    return dict(bytes=path.stat().st_size, sha256=core_lab.file_sha(path))


def copy_one(source, target):
    before = fingerprint(source)
    with source.open("rb") as src, target.open("xb") as dest:
        remaining = before["bytes"]
        while remaining:
            part = src.read(min(remaining, 256 << 10))
            if not part:
                raise ValueError("Truncated source")
            dest.write(part)
            remaining -= len(part)
        if src.read(1):
            raise ValueError("Growing source")
    if before != fingerprint(source) or before != fingerprint(target):
        raise ValueError("Input changed while copying")
    return dict(name=target.name, **before)


def validate(path, item, turn=None):
    if turn is None:
        data = path.read_bytes()
        if data.count(core_lab_save.TURN) != 1:
            raise ValueError("Expected a single XP2 turn header")
        turn = core_lab_save.uint(data, data.index(core_lab_save.TURN)+16)
    return classify(path,item,turn)


def classify(path,item,turn):
    import struct
    from core_fresh import _key,header
    data=path.read_bytes()
    def mode(name):
        tag=struct.pack("<5I",_key("GAME_MODE"),3,0,0,_key(name))
        return data.count(tag)==2
    if mode("SINGLEPLAYER"):
        result,_=core_lab_save.read_save(path,core_lab.GUID,[],turn,item["sha256"],single_preview=True)
        return result
    if not (mode("HOTSEAT") or mode("LAN")) or turn!=1:
        raise ValueError("Need a PC XP2 single-player preview save or T1 two-human Duel Hot Seat save")
    result,world=core_lab_save.read_save(path,core_lab.GUID,[],turn,item["sha256"])
    header(data,3)
    tiles=44*26
    if ((result["width"],result["height"],len(result["scores"]))!=(44,26,2)
            or struct.unpack_from("<I",world,1864)[0]!=turn
            or struct.unpack_from("<II",world,1888)!=(44,26)
            or core_lab_save.uint(world,1906)!=_key("MAPSIZE_DUEL")
            or any(not world.startswith(struct.pack("<4I",i,tiles,44,tiles),result["grid_offset"]-4+i*(2*tiles+20)) for i in range(5))):
        raise ValueError("Inconsistent XP2 two-player T1 grid")
    result.update(map_size="MAPSIZE_DUEL",dialect="xp2-hotseat" if mode("HOTSEAT") else "xp2-lan-duel")
    return result


def sample(save, destination):
    source = checked(save)
    if source.suffix.lower() != ".civ6save":
        raise ValueError("Expected .Civ6Save")
    return source, copy_one(source, destination / SAVE)


def inspect(save):
    with tempfile.TemporaryDirectory(prefix="xp2-preview-") as tmp:
        folder = Path(tmp)
        _, item = sample(save, folder)
        return validate(folder / SAVE, item)


def check_databases(folder, receipt):
    _, counts = core_lab.snapshot(folder)
    core_play.localization(folder / core_play.LOCALIZATION, [])
    db = folder / "DebugGameplay.sqlite"
    core_play.check_definitions(db, receipt["leader_keys"], receipt["governor_modifiers"])
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro&immutable=1", uri=True)) as con:
        con.execute("PRAGMA trusted_schema=OFF")
        rows = con.execute("SELECT GridWidth,GridHeight FROM Maps WHERE MapSizeType=?",
                           (receipt["map_size"],)).fetchall()
        if rows != [(receipt["width"], receipt["height"])]:
            raise ValueError("Save disagrees with Gameplay Maps")
    return counts


def summary(folder, files, receipt, origin):
    if origin not in ORIGINS:
        raise ValueError("Declare the origin of the supplied databases")
    return dict(schema=SCHEMA if receipt["dialect"]=="xp2-single-preview" else "xp2-duel-v1", turn=receipt["turn"], database_origin=origin, files=files,
                receipt=receipt, counts=check_databases(folder, receipt))


def seal(save, snapshot, turn, digest, origin):
    if not isinstance(digest, str) or type(turn) is not int or turn < 1:
        raise ValueError("Expected a pinned turn and digest")
    snapshot = checked(snapshot, directory=True)
    ROOT.mkdir(exist_ok=True)
    root = checked(ROOT, directory=True)
    # Only a completed batch gets an archive.json. No user-selected destination.
    with tempfile.TemporaryDirectory(prefix=".preview-", dir=root) as temp:
        folder = Path(temp)
        src, item = sample(save, folder)
        if item["sha256"] != digest.lower():
            raise ValueError("Save SHA-256 mismatch")
        receipt = validate(folder / SAVE, item, turn)
        files = [item, *(copy_one(snapshot / name, folder / name) for name in DBS)]
        report = summary(folder, files, receipt, origin)
        for file, entry in zip([src, *(snapshot / name for name in DBS)], files):
            if dict(name=entry["name"], **fingerprint(file)) != entry:
                raise ValueError("Input changed while sealing")
        (folder / "archive.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf8")
        target = root / ("save-" + folder.name.removeprefix(".preview-"))
        if os.path.lexists(target):
            raise FileExistsError("Archive already exists")
        folder.rename(target)
        return target


def verify(folder):
    folder = checked(folder, directory=True)
    if folder.parent != checked(ROOT, directory=True) or not folder.name.startswith("save-"):
        raise ValueError("Expected an isolated save_archive directory")
    manifest = checked(folder / "archive.json", limit=1 << 20)
    report = json.loads(manifest.read_bytes())
    files = [dict(name=n, **fingerprint(folder / n)) for n in (SAVE, *DBS)]
    if not isinstance(report, dict) or files != report.get("files"):
        raise ValueError("Archive digest mismatch")
    receipt = validate(folder / SAVE, files[0])
    if report != summary(folder, files, receipt, report.get("database_origin")):
        raise ValueError("Archive evidence mismatch")
    return report


def cli(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("inspect").add_argument("save", type=Path)
    create = sub.add_parser("seal")
    create.add_argument("save", type=Path)
    create.add_argument("--snapshot", type=Path, required=True)
    create.add_argument("--database-origin", choices=ORIGINS, required=True)
    create.add_argument("--expect-turn", type=int, required=True)
    create.add_argument("--expect-save-sha256", required=True)
    sub.add_parser("verify").add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.mode == "inspect":
            return inspect(args.save)
        folder = seal(args.save, args.snapshot, args.expect_turn, args.expect_save_sha256,
                      args.database_origin) if args.mode == "seal" else checked(args.folder, directory=True)
        result = verify(folder)
        return dict(archive=str(folder), database_origin=result["database_origin"],
                    turn=result["turn"], map_size=result["receipt"]["map_size"],
                    sha256=result["files"][0]["sha256"])
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    print(json.dumps(cli(), ensure_ascii=False, indent=2))
