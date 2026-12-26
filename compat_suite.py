"""Run or recheck the bundled, ordered XP2 regression scenarios."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import secrets

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"
SMOKE = HERE / "examples/Smoke"
EVENTS = {
    "city": ("CityPopulationChanged", "CityInitialized"),
    "units": ("UnitDamageChanged", "ImprovementAddedToMap", "ImprovementRemovedFromMap"),
    "rules": ("ResearchChanged", "CivicChanged", "UnitGreatPersonCreated"),
    "events": ("RemotePlayerTurnBegin", "RemotePlayerTurnEnd", "CityPopulationChanged",
               "ResearchChanged", "CivicChanged", "PlayerTurnActivated", "PlayerTurnDeactivated"),
    "solo": (),
}


def required(key):
    events = ["GameEvents.OnGameTurnStarted", *("Events." + name for name in EVENTS[key])]
    if key == "units":
        events.append("GameEvents.OnImprovementPillaged")
    return events


def catalog(key):
    path = HERE / "scenarios" / ("reg_" + key + ".json")
    raw = path.read_bytes()
    items = json.loads(raw)
    categories = Counter()
    names = set()
    for item in items:
        name = item["name"]
        if name in names or not isinstance(item.get("expected"), str) or not item["code"].strip():
            raise ValueError("Duplicate step, empty code or missing assertion")
        names.add(name)
        categories[name.split(".")[0]] += 1
    control = sum(categories[k] for k in ("setup", "actor", "move"))
    return dict(scenario=key, sha256=hashlib.sha256(raw).hexdigest(), categories=dict(categories),
                steps=len(items), controls=control, checks=len(items)-control, required=required(key))


def build_args(key, folder):
    base = ["--archive", str(folder), "--scenario", str(HERE / "scenarios" / ("reg_" + key + ".json"))]
    for event in required(key):
        base.extend(["--require-event", event])
    if key == "solo":
        return ["solo_world.py", *base, "--more", "2", "--watch", "ModKitSolo"]
    return ["d_lab.py", "run", *base, "--project", str(SMOKE), "--actions", "--settle",
            "--turns", "2", "--state-detail", "--cpus", "2"]


def recheck(key, folder):
    import d_report as dr
    info = catalog(key)
    if folder.parent != RUNS or folder.resolve(strict=True) != folder:
        raise ValueError("Use a local run folder")
    if key == "solo":
        import solo_world
        req = dr.read(folder, "request")
        if (req["scenario_sha256"] != info["sha256"] or req["required"] != required(key)
                or req["cut"] != req["first"] or req["end"] - req["cut"] != 2
                or req["projects"] or req["watch"] != ["ModKitSolo"]
                or dr.seal(folder) != dr.read(folder, "seal")):
            raise ValueError("Solo scenario or receipts changed")
        result = solo_world.verify(folder)
        if result != dr.read(folder, "results"):
            raise ValueError("Solo summary changed")
        return dict(info, batch=folder.name, first=result["first"], end=result["final"],
                    checkpoints=len(result["checks"]), profile=req["compatibility"]["profile"])
    import d_project
    import d_lab
    result = dr.verify(folder)
    meta = dr.read(folder, "session")
    project = dr.read(folder, "project")
    source = d_project.manifest(SMOKE)
    args = d_lab.parse(build_args(key, HERE)[1:])
    plan = dr.read(folder, "plan")
    steps = list(d_lab.ds.checkpoints(d_lab.scenario(args)))
    for row in steps:
        if row["name"] == "world":
            row["code"] = "return LabState(true,GameInfo.Buildings)"
    if (plan[1:] != steps or result["players"] != 2 or result["end"] != 3 or
            not meta["state_detail"] or not meta["actions"] or not meta["settle"] or
            meta["required"] != required(key) or meta.get("real_map") or project["snapshot_only"] or
            any(project[k] != source[k] for k in ("mod", "version", "manifest", "actions"))):
        raise ValueError("Wrong fixture, actions, required events or test plan")
    return dict(info, batch=folder.name, first=result["start"], end=result["end"],
                checkpoints=result["checks"], profile=meta["compatibility"]["profile"],
                simultaneous_private_mib=result["memory"]["total_private_mib"])


def duel_baseline(folder):
    """Use only frozen inputs. Scheduling and build-cache hits may differ."""
    import d_report as dr
    project = dr.read(folder, "project")
    worker = dr.read(folder / "0", "inputs")
    session = dr.read(folder, "session")
    return (project["manifest"], project["source"], project["db"], worker["save"],
            worker["hashes"], worker["sources"], session["code"], session["seed"])


def check_baselines(results):
    first = None
    for row in results:
        if row["scenario"] == "solo":
            continue
        current = duel_baseline(RUNS / row["batch"])
        if first is not None and first != current:
            raise ValueError("Different dual-seat inputs in one suite")
        first = current


def replay(folder):
    if folder.parent != RUNS or folder.resolve(strict=True) != folder:
        raise ValueError("Use this checkout's run directory")
    doc = json.loads((folder / "suite.json").read_bytes())
    keys = doc["requested"]
    if not keys or len(keys) != len(set(keys)) or any(k not in EVENTS for k in keys):
        raise ValueError("Invalid suite selection")
    results = [recheck(key, RUNS / row["batch"]) for key, row in zip(keys, doc["runs"], strict=True)]
    if len({r["profile"] for r in results}) != 1 or results != doc["runs"]:
        raise ValueError("Suite receipts changed")
    check_baselines(results)
    return dict(status="PASS", suite=folder.name, scenarios=keys,
                steps=sum(r["steps"] for r in results), checks=sum(r["checks"] for r in results),
                batches=[r["batch"] for r in results])


def execute(args, keys):
    import d_queue
    import compat_runtime
    compat_runtime.require_runtime()
    folders = {}
    for kind in {"solo" if k == "solo" else "duel" for k in keys}:
        path = getattr(args, kind)
        if not path and (HERE / "community.py").is_file():
            import community
            path = community.selection(kind)
        if not path and kind == "duel":
            path = d_queue.d_lab.ds.DEFAULT
        if not path:
            raise ValueError("Supply --" + kind + " ARCHIVE")
        folders[kind] = Path(path).resolve(strict=True)
    out = RUNS / ("suite-" + time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(4))
    out.mkdir(parents=True)
    print(out, flush=True)
    receipts = []
    for key in keys:
        command = build_args(key, folders["solo" if key == "solo" else "duel"])
        if key != "solo" and d_queue.live():
            command = ["d_queue.py", "run", *command[1:]]
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", *command], cwd=HERE,
                              capture_output=True, encoding="utf8", errors="replace")
        log = proc.stdout + "\n" + proc.stderr
        (out / (key + ".log")).write_text(log, encoding="utf8")
        paths = [Path(s) for s in proc.stdout.splitlines()
                 if re.fullmatch(r"(?:dlab|solo)-\d{8}-\d{6}-[a-z0-9]+", s.rsplit("\\", 1)[-1])]
        if proc.returncode or len(paths) != 1:
            raise ValueError("Failed %s, check %s.log in the local suite directory" % (key, key))
        row = recheck(key, paths[0])
        receipts.append(row)
        print(json.dumps(dict(scenario=key, batch=row["batch"], checks=row["checks"])), flush=True)
    (out / "suite.json").write_text(json.dumps(dict(requested=keys, runs=receipts), indent=2), encoding="utf8")
    return replay(out)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true")
    group.add_argument("--run", nargs="+", choices=[*EVENTS, "duel", "all"])
    group.add_argument("--verify", type=Path)
    p.add_argument("--duel", type=Path)
    p.add_argument("--solo", type=Path)
    args = p.parse_args(argv)
    if args.list:
        result = [catalog(k) for k in EVENTS]
    elif args.verify:
        result = replay(args.verify.absolute())
    else:
        keys = list(EVENTS) if args.run == ["all"] else list(EVENTS)[:-1] if args.run == ["duel"] else args.run
        if len(set(keys)) != len(keys) or any(k not in EVENTS for k in keys):
            p.error("Use all or duel alone, or select individual scenarios once")
        result = execute(args, keys)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, ValueError, RuntimeError, OSError, TypeError) as exc:
        print("BLOCKED:", str(exc), file=sys.stderr)
        sys.exit(1)
