"""Local, offline XP2 tests. Run from the repository root. See AGENTS.md."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"
GUIDE = ("Gathering Storm: create a new Hot Seat Duel game with two local human "
         "players on separate teams. Save on turn 1, exit Civ VI, then retry prepare --auto.")


def emit(**fields):
    print(json.dumps(fields,ensure_ascii=True),flush=True)


def doctor(args):
    if args.game_root:
        if args.game_root.drive.startswith("\\"):
            raise ValueError("Select a local Windows installation")
        os.environ["CIV6_GAME"]=str(args.game_root.resolve(strict=True))
    import installation as i, core_lab as lab, core_play, core_payload, save_archive, profiles
    import compat_runtime
    report=compat_runtime.runtime_report()
    if not report["ok"]:
        emit(status="BLOCKED",runtime=report)
        return 1
    if not i.EXE.is_file():
        raise FileNotFoundError("Windows Steam installation not found. Use doctor --game-root PATH")
    native=lab.PINNED | {core_play.ICU:core_play.ICU_SHA,core_payload.CONGRESS:core_payload.CONGRESS_SHA}
    for f,sha in native.items():
        if not f.resolve(strict=True).is_relative_to(i.GAME) or lab.file_sha(f)!=sha:
            raise ValueError("Unsupported installation file: "+f.name)
    compiler,_,_=i.toolchain()
    if args.build:
        with tempfile.TemporaryDirectory() as tmp:
            lab.build(Path(tmp))
    if args.game_root:
        profiles.record(i.CONFIG,{"game":str(i.GAME)})
    missing=[n for n in save_archive.DBS if not (i.CACHE/n).is_file()]
    emit(status="READY",runtime=report,native_files=len(native),compiler=compiler.name,built=args.build,
         free_mib=shutil.disk_usage(HERE).free//2**20,missing_cache=missing,
         next=GUIDE if missing else "prepare --auto")


def candidates(kind,limit):
    from win32com.shell import shell,shellcon
    import installation as i, save_archive as sa
    docs=Path(shell.SHGetFolderPath(0,shellcon.CSIDL_PERSONAL,None,0))
    folder=docs/"My Games"/i.TITLE/"Saves"/("Single" if kind=="solo" else "Hotseat")
    if not folder.is_dir():
        return
    for save in sorted(folder.glob("*.Civ6Save"),key=lambda x:x.stat().st_mtime_ns,reverse=True)[:limit]:
        try:
            r=sa.inspect(save)
        except (ValueError,OSError):
            continue
        if (r["dialect"]=="xp2-single-preview")== (kind=="solo"):
            yield save,r


def selection(kind):
    import save_archive as sa
    config=RUNS/(kind+".json")
    if not config.is_file():
        raise ValueError("No local "+kind+" archive. Run prepare --kind "+kind+" --auto")
    name=json.loads(config.read_bytes())["archive"]
    if not re.fullmatch(r"save-[a-z0-9_]+",name):
        raise ValueError("Invalid local selection")
    folder=RUNS/name
    report=sa.verify(folder)
    if (report["schema"]==sa.SCHEMA)!=(kind=="solo"):
        raise ValueError("Archive type mismatch")
    return folder


def prepare(args):
    import installation as i, save_archive as sa, profiles, psutil
    source=sa.checked(args.cache or i.CACHE,directory=True)
    def idle():
        if source==i.CACHE.resolve() and any((p.info["name"] or "").lower() in
                ("civilizationvi.exe","civilizationvi_dx12.exe") for p in psutil.process_iter(["name"])):
            raise RuntimeError("Active client. Do not close it automatically. Retry after normal exit.")
        for name in sa.DBS:
            if not (source/name).is_file() or any((source/(name+suffix)).exists() for suffix in ("-wal","-journal","-shm")):
                raise ValueError("Missing or busy "+name+". Supply offline Cache with --cache PATH")
    idle()
    if args.auto:
        import core_play
        item=None
        for save,receipt in candidates(args.kind,100):
            try:
                core_play.check_definitions(source/"DebugGameplay.sqlite",receipt["leader_keys"],receipt["governor_modifiers"])
            except ValueError:
                continue
            item=save,receipt
            break
        if not item:
            raise ValueError(GUIDE if args.kind=="duel" else "No supported XP2 single-player preview save found")
        save,receipt=item
    else:
        save=args.save.absolute()
        receipt=sa.inspect(save)
    kind="solo" if receipt["dialect"]=="xp2-single-preview" else "duel"
    folder=sa.seal(save,source,receipt["turn"],receipt["sha256"],"compatibility-only")
    idle()
    sa.verify(folder)
    profiles.record(RUNS/(kind+".json"),{"archive":folder.name})
    emit(status="PREPARED",kind=kind,archive=folder.name,turn=receipt["turn"],origin="compatibility-only")


def child(program,*args):
    return subprocess.run([sys.executable,"-B","-X","utf8",str(HERE/program),*map(str,args)],cwd=HERE).returncode


def main(argv):
    if not sys.platform=="win32" or sys.maxsize<=2**32:
        raise RuntimeError("Use 64-bit Python on Windows")
    if RUNS.exists() and (not RUNS.is_dir() or RUNS.resolve()!=RUNS):
        raise RuntimeError("Expected a local runs directory without links")
    if Path.cwd().resolve()!=HERE:
        raise ValueError("Change to the repository root first")
    commands={"runtime","compare","coverage","capacity","data","scaffold","suite"}
    if argv and argv[0]=="export":
        return child("compat_compare.py",*argv)
    if argv and argv[0]=="compare" and len(argv)>1 and argv[1] not in ("compare","export","--help","-h"):
        return child("compat_compare.py",*argv)
    if argv and argv[0] in commands:
        return child("compat_"+argv[0]+".py",*argv[1:])
    if argv and argv[0] in ("run","solo","inspect","queue","submit"):
        mode,*args=argv
        if mode=="inspect":
            return child("d_lab.py","inspect",*args)
        if mode=="queue":
            return child("d_queue.py",*args)
        single=mode=="solo"
        if not any(x in args for x in ("--archive","--help","-h","--verify","--diagnose")):
            args.extend(("--archive",selection("solo" if single else "duel")))
        if single:
            return child("solo_world.py",*args)
        if mode=="submit":
            return child("d_queue.py","run","run",*args)
        return child("d_lab.py","run",*args)
    p=argparse.ArgumentParser(description=__doc__,epilog="Also: inspect, run, submit, queue, solo, runtime, data, coverage, suite, compare, export, capacity, scaffold. Use --help after the command.")
    sp=p.add_subparsers(dest="mode",required=True)
    a=sp.add_parser("doctor")
    a.add_argument("--game-root",type=Path)
    a.add_argument("--build",action="store_true")
    a=sp.add_parser("prepare")
    g=a.add_mutually_exclusive_group(required=True)
    g.add_argument("--save",type=Path)
    g.add_argument("--auto",action="store_true")
    a.add_argument("--cache",type=Path)
    for cmd in (a,sp.add_parser("saves")):
        cmd.add_argument("--kind",choices=("duel","solo"),default="duel")
    a=sp.add_parser("smoke")
    a.add_argument("--players",type=int,choices=range(2,9),default=2)
    a.add_argument("--real-map",type=Path)
    sp.add_parser("map")
    sp.add_parser("verify").add_argument("batch",type=Path)
    args=p.parse_args(argv)
    if args.mode=="doctor":
        return doctor(args) or 0
    elif args.mode=="prepare":
        prepare(args)
    elif args.mode=="saves":
        emit(saves=[dict(turn=r["turn"],size=[r["width"],r["height"]],digest=r["sha256"][:12])
                    for _,r in candidates(args.kind,100)])
    elif args.mode=="smoke":
        opt=["--real-map",args.real_map] if args.real_map else []
        return child("d_lab.py","run","--project","examples/Smoke","--archive",selection("duel"),
                     "--scenario","scenarios/smoke.json","--watch","CommunityTurn","--turns","2",
                     "--state-detail","--require-event","GameEvents.OnGameTurnStarted",
                     "--players",args.players,"--settle","--cpus","2",*opt)
    elif args.mode=="map":
        import d_realmap
        emit(**d_realmap.export(selection("duel")))
    elif args.mode=="verify":
        if (args.batch/"suite.json").exists():
            return child("compat_suite.py","--verify",args.batch)
        if (args.batch/"request.json").exists():
            return child("solo_world.py","--verify",args.batch)
        return child("d_lab.py","verify",args.batch)
    return 0


if __name__=="__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as err:
        emit(status="ERROR",message=str(err),error=type(err).__name__)
        sys.exit(1)
