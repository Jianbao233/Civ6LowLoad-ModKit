"""Inventory declared Gameplay Lua and compare it to verified D event receipts.

Static analysis requires only Python. It recognizes direct event expressions,
member calls and GameInfo table references. It does not run Lua or resolve
scopes, control flow, aliases, types, included files or dependencies. Native
counts measure messages in a worker, never execution of a particular callback.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re
import sys
from typing import NamedTuple
import xml.etree.ElementTree as ET


HERE = Path(__file__).resolve().parent
IDENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
BUSES = ("Events", "GameEvents", "LuaEvents")
API_TABLES = frozenset(("Game", "Map", "GameConfiguration", "MapConfiguration", "UnitManager",
                        "CityManager", "PlayerManager", "Players", "PlayerConfigurations", "DB",
                        "TerrainBuilder", "ResourceBuilder", "ImprovementBuilder", "Locale", "Network",
                        "GameEffects", "UI", "ExposedMembers"))
LONG = re.compile(r"\[(=*)\[")
LEXEME = re.compile(r"\s+|--|[A-Za-z_]\w*|\.\.\.?|::|==|.", re.ASCII)


class Token(NamedTuple):
    text: str
    line: int
    literal: str | None = None


def tokenize(source):
    """Skip comments. Quoted/long strings remain single opaque tokens."""
    src = source.replace("\r\n", "\n").replace("\r", "\n")
    result = []
    pos, line = 0, 1
    while pos < len(src):
        match = LEXEME.match(src, pos)
        start, pos, value = pos, match.end(), match[0]
        comment = value == "--"
        bracket = LONG.match(src, pos if comment else start) if comment or value == "[" else None
        literal = None
        if bracket:
            end = "]" + bracket[1] + "]"
            close = src.find(end, bracket.end())
            if close < 0:
                raise ValueError(f"Unclosed Lua long bracket on line {line}")
            literal = src[bracket.end():close].removeprefix("\n")
            pos = close + len(end)
        elif comment:
            end = src.find("\n", pos)
            pos = end if end >= 0 else len(src)
        elif value in ('"', "'"):
            while pos < len(src) and src[pos] not in (value, "\n"):
                pos += 2 if src[pos] == "\\" else 1
            if pos >= len(src) or src[pos] != value:
                raise ValueError(f"Unclosed Lua string on line {line}")
            if "\\" not in src[start+1:pos]:
                literal = src[start+1:pos]
            pos += 1
        if not comment and not value.isspace():
            result.append(Token(src[start:pos], line, literal))
        line += src.count("\n", start, pos)
    return result


def selected_files(root, criteria):
    """Mirror D's action order without opening inactive inputs or importing XP2."""
    manifests = list(root.glob("*.modinfo"))
    if len(manifests) != 1:
        raise ValueError("Expected a directory containing one .modinfo")
    path = manifests[0]
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("Invalid manifest path")
    raw = path.read_bytes()
    if b"<!DOCTYPE" in raw.upper() or b"\0" in raw:
        raise ValueError("Expected UTF-8 XML without DOCTYPE")
    mod = ET.fromstring(raw.decode("utf-8-sig"))
    if mod.tag != "Mod" or not mod.get("id"):
        raise ValueError("Expected a Mod manifest")
    available, rows = set(), []
    for action in mod.findall("InGameActions/*"):
        if action.tag not in ("UpdateDatabase", "AddGameplayScripts"):
            continue
        condition = action.get("criteria")
        if condition:
            available.add(condition)
        enabled = not condition or condition in criteria
        files = action.findall("File")
        if enabled and (not files or files != action.findall(".//File")):
            raise ValueError("Expected direct action files")
        for item in files:
            rel = (item.text or "").strip().replace("\\", "/")
            parts = rel.split("/")
            if ":" in rel or any(not p or p.endswith((".", " ")) or PureWindowsPath(p).is_reserved()
                                 for p in parts):
                raise ValueError("Expected a relative action path")
            row = dict(name=action.attrib["id"], action=action.tag, criteria=condition,
                       order=int(action.findtext("Properties/LoadOrder", "0")), enabled=enabled, file=rel)
            if enabled:
                target = root
                for part in parts:
                    target = target / part
                    if target.is_symlink() or getattr(target.lstat(), "st_file_attributes", 0) & 1024:
                        raise ValueError("Linked action input")
                if (target.resolve(strict=True) != target or not target.is_file()
                        or not 0 < target.stat().st_size <= 8 * 1024**2):
                    raise ValueError(f"Invalid action file {rel}")
                row["sha256"] = hashlib.sha256(target.read_bytes()).hexdigest()
            rows.append(row)
    if not any(row["enabled"] for row in rows):
        raise ValueError(f"No active Gameplay or database action. Available criteria: {sorted(available)}")
    return dict(mod=mod.get("id"), version=mod.get("version"), manifest=hashlib.sha256(raw).hexdigest(),
                available_criteria=sorted(available), criteria=sorted(set(criteria) & available),
                actions=sorted(rows, key=lambda r: r["order"]))


def script_text(root, row):
    raw = (root / row["file"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != row["sha256"]:
        raise ValueError("Script changed during analysis")
    # core_payload stages utf-8-sig source via read_text (universal newlines).
    source = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    if "\x00" in source or source.startswith("\x1b"):
        raise ValueError("Expected Lua source")
    return source


def scan(source, file, events, operations, apis, uncertain):
    tokens = tokenize(source)
    words = [t.text for t in tokens] + [""] * 8
    handled = set()

    def selector(i):
        if words[i] == "." and IDENT.fullmatch(words[i+1]):
            return words[i+1], i + 2
        if words[i] == "[" and words[i+2] == "]":
            key = tokens[i+1].literal
            if key and IDENT.fullmatch(key):
                return key, i + 3
        return None, i

    for i, token in enumerate(tokens):
        key, prev = token.text, words[i-1]
        site = dict(file=file, line=token.line)
        if i in handled:
            continue
        if key in BUSES:
            name, p = selector(i+1)
            op, end = selector(p)
            if prev in (".", ":") or not name:
                uncertain.append(dict(**site, reason="indirect or dynamic event bus", bus=key))
                continue
            full = key + "." + name
            if words[p] == "(":
                op, end = "Call", p
            if words[end] != "(" or op not in ("Add", "Remove", "Call", "TestAny", "TestAll"):
                uncertain.append(dict(**site, reason="unresolved event reference", event=full))
                continue
            handled.update(range(i+1, end))
            if op == "Add":
                events[full].append(site)
            else:
                operations[full + "." + op].append(site)
        elif key in ("include", "require", "dofile", "loadfile", "loadstring", "load") and prev != "function":
            uncertain.append(dict(**site, reason="external or generated Lua", operation=key))
        elif key == "GameInfo":
            name, _ = selector(i+1)
            if name:
                apis["GameInfo." + name, "table"].append(site)
                handled.add(i+1)
            else:
                uncertain.append(dict(**site, reason="indirect GameInfo lookup"))
        elif key in (".", ":", "["):
            if key == ":":
                member, end = words[i+1], i+2
            else:
                member, end = selector(i)
            if not member or not IDENT.fullmatch(member):
                if key == "[" and prev in API_TABLES and prev not in ("Players", "PlayerConfigurations"):
                    uncertain.append(dict(**site, reason="dynamic API member", receiver=prev))
                continue
            if words[i-2] == "function" or words[end] == "=":
                continue
            if member == "Add":
                uncertain.append(dict(**site, reason="unresolved Add receiver"))
                continue
            if words[end] != "(":
                if prev in API_TABLES and key != ":":
                    apis[prev + "." + member, "reference"].append(site)
                continue
            if prev in ("string", "table", "math", "coroutine", "os", "io", "debug"):
                continue
            receiver = prev if IDENT.fullmatch(prev) else "?"
            delimiter = ":" if key == ":" else "."
            apis[receiver + delimiter + member, "member-call"].append(site)


def native_bridges():
    """Use the shipped queue receivers, excluding Lua-only synthetic messages."""
    names = set()
    for path in HERE.glob("core_*events.inl"):
        src = re.sub(r"//[^\n]*|/\*.*?\*/", "", path.read_text(encoding="utf-8-sig"), flags=re.S)
        names.update(re.findall(r'\bevent\.name\s*=\s*"(\w+)"', src))
    if not names:
        raise ValueError("No native queue definitions found")
    return names


def event_row(name, bridges, workers=None):
    bus, event = name.split(".")
    if bus == "GameEvents":
        bridge = "synchronous" if event != "_other" else "unknown"
    elif bus == "Events" and event in bridges:
        bridge = "queued"
    else:
        bridge = "none"
    row = dict(name=name, bridge=bridge, status="unbridged" if bridge == "none" else "unknown")
    if workers is not None:
        counts = [seat["native"].get(name, 0) for seat in workers]
        row.update(counts=counts, missing_seats=[i for i, n in enumerate(counts) if not n])
        if bridge in ("queued", "synchronous"):
            row["status"] = "native_triggered" if all(counts) else "bridged_not_triggered"
        if bus == "Events":
            row["unbridged_seats"] = [i for i, seat in enumerate(workers) if event in seat["unbridged"]]
    return row


def inspect(project, criteria=(), *, shared_criteria=False):
    root = Path(project).resolve(strict=True)
    plan = selected_files(root, criteria)
    if not shared_criteria and set(criteria) - set(plan["available_criteria"]):
        raise ValueError(f"Unknown criterion. Available criteria: {plan['available_criteria']}")
    events, operations, apis = defaultdict(list), defaultdict(list), defaultdict(list)
    files, uncertain = [], []
    bridges = native_bridges()
    for row in plan["actions"]:
        if row["enabled"] and row["action"] == "AddGameplayScripts":
            src = script_text(root, row)
            scan(src, row["file"], events, operations, apis, uncertain)
            files.append(dict(file=row["file"], sha256=row["sha256"], criterion=row["criteria"],
                              staged_sha256=hashlib.sha256(src.encode("utf-8")).hexdigest()))
    return dict(**plan, files=files, uncertain=[dict(status="unknown", **item) for item in uncertain],
                events=[dict(**event_row(k, bridges), sites=v) for k, v in sorted(events.items())],
                event_operations=[dict(name=k, sites=v) for k, v in sorted(operations.items())],
                apis=[dict(name=k, kind=kind, sites=v) for (k, kind), v in sorted(apis.items())])


def match_project(projects, db, session):
    import d_project

    if session["mode"] != "run" or session.get("joint"):
        raise ValueError("Use --run alone for a combined or adapted scenario")
    matches = [(root, p) for root, p in projects if db["mod"] == p["mod"] and db["manifest"] == p["manifest"]]
    if len(matches) != 1:
        raise ValueError("Run does not identify exactly one selected project and manifest")
    root, project = matches[0]
    if "run" in project:
        raise ValueError("Use one run per project. Compare repeated runs separately")
    plan = d_project.manifest(root, project["criteria"])
    active = [r for r in project["actions"] if r["enabled"]]
    if (any(db[k] != plan[k] for k in ("mod", "version", "manifest", "actions"))
            or active != [r for r in plan["actions"] if r["enabled"]]):
        raise ValueError("Changed project actions, criteria or file digests")
    return project


def verified_run(root, projects, requested):
    """Revalidate the seal, commands and every worker before using its counters."""
    import d_report

    root = Path(root).resolve(strict=True)
    seal = (root / "seal.json").read_bytes()
    summary = d_report.verify(root)
    db = d_report.read(root, "project")
    session = d_report.read(root, "session")
    if summary["status"] != "PASS" or not 2 <= summary["players"] <= 8:
        raise ValueError("Expected a complete D run")
    project = match_project(projects, db, session) if projects else None
    sources = d_report.core_play.source_hashes()
    code = d_report.sources()
    runner_current = all(code[k] == session["code"].get(k) for k in
                         ("d_lab.py", "d_project.py", "d_report.py", "d_session.py"))
    host_current = True
    workers = []
    for seat in range(summary["players"]):
        folder = root / str(seat)
        data = d_report.read(folder, "inputs")
        ext = data["extensions"]
        hashes = ext["hashes"]
        if hashes["runtime/host.lua"] != data["sources"]["core_runtime.lua"]:
            raise ValueError("Worker runtime differs from its recorded source")
        host_current &= data["sources"] == sources
        if project:
            if not host_current:
                raise ValueError("Host changed. Use --run alone for historical receipts")
            if ext["scripts"] != len(project["files"]) or any(
                    hashes[f"runtime/input{i}.lua"] != row["staged_sha256"]
                    for i, row in enumerate(project["files"])):
                raise ValueError("Worker Lua inputs differ from selected Gameplay scripts")
        # d_report.verify checked these per-seat results against worker.log
        # with core_play.verify. Ignore callbacks, aggregate totals and .Call.
        gp = d_report.read(folder, "results")["gameplay"]
        native = {bus + "." + k: n for bus, key in (("Events", "delivered"), ("GameEvents", "notifications"))
                  for k, n in gp[key].items() if k != "_other"}
        if any(type(n) is not int or n <= 0 for n in native.values()):
            raise ValueError("Invalid native message count")
        workers.append(dict(native=native, unbridged=gp["unbridged_events"],
                            unnamed=gp["notifications"].get("_other", 0)))
    if ((root / "seal.json").read_bytes() != seal or json.loads(seal) != d_report.seal(root)
            or (root / "failure.json").exists()):
        raise ValueError("Receipts changed during coverage review")
    bridges = native_bridges()
    native_names = set().union(*(w["native"] for w in workers))
    gaps = {"Events." + k for w in workers for k in w["unbridged"]}
    if native_names & gaps:
        raise ValueError("Contradictory native and unbridged event receipts")
    if not host_current:
        # A historical run can identify messages it actually delivered. Do
        # not infer missing queue bindings from a different host revision.
        bridges = {k.split(".")[1] for k in native_names if k.startswith("Events.")}
    elif any(k.startswith("Events.") and k.split(".")[1] not in bridges for k in native_names):
        raise ValueError("Native receipt does not match the queue receivers")
    seen = sorted(native_names | gaps | set(requested))
    rows = [event_row(k, bridges, workers) for k in seen]
    if not host_current:
        for row in rows:
            if row["name"] not in native_names and row["name"] not in gaps:
                row.update(status="unknown", bridge="unknown")
    run = dict(seal_sha256=hashlib.sha256(seal).hexdigest(), scope="matched-project" if project else "run-only",
               mode=session["mode"], joint=bool(session.get("joint")), host_current=host_current,
               runner_current=runner_current, players=summary["players"], start=summary["start"], end=summary["end"],
               snapshot_only=db.get("snapshot_only"), events=rows, unnamed_notifications=[w["unnamed"] for w in workers])
    if not runner_current:
        run["warning"] = "Runner sources differ. Counts apply to this recorded run only."
    if project:
        project["run"] = run["seal_sha256"]
        for item in project["events"]:
            item.update(event_row(item["name"], bridges, workers))
    return run


def coverage(projects=(), criteria=(), runs=(), required=(), strict=False):
    if strict and not projects:
        raise ValueError("--strict requires --project to check subscriptions against a matched run")
    if not projects and not runs:
        raise ValueError("Specify --project or --run")
    if any(not re.fullmatch(r"(Events|GameEvents)\.[A-Za-z_][A-Za-z_0-9]*", k)
           or k == "GameEvents._other" for k in required):
        raise ValueError("Require a named Events or GameEvents message")
    selected = [(Path(p).resolve(strict=True), inspect(p, criteria, shared_criteria=True)) for p in projects]
    allowed = set().union(*(p["available_criteria"] for _, p in selected))
    if set(criteria) - allowed:
        raise ValueError(f"Unknown criterion. Available criteria: {sorted(allowed)}")
    receipts = [verified_run(root, selected, required) for root in runs]
    if len({r["seal_sha256"] for r in receipts}) != len(receipts):
        raise ValueError("Duplicate run")
    failures = []
    for i, (_, p) in enumerate(selected):
        p["counts"] = dict(Counter(row["status"] for row in p["events"]))
        if (strict or required) and "run" not in p:
            failures.append(dict(project=i, reason="no matched run"))
        if strict:
            if p["uncertain"]:
                failures.append(dict(project=i, reason="unresolved Lua references"))
            for row in p["events"]:
                if row["status"] != "native_triggered":
                    failures.append(dict(project=i, reason=row["status"], event=row["name"]))
    for i, run in enumerate(receipts):
        if strict and any(run["unnamed_notifications"]):
            failures.append(dict(run=i, reason="unidentified GameEvents notifications"))
        for row in run["events"]:
            if ((row["name"] in required and row["status"] != "native_triggered")
                    or (strict and row["status"] == "unbridged")):
                failures.append(dict(run=i, reason=row["status"], event=row["name"]))
    return dict(scope="InGame AddGameplayScripts entry files only. API candidates are lexical, not tested.",
                evidence="Worker native counts in seat order. No callback, business logic or retail parity claim.",
                policy="native_triggered requires every seat. Run-only evidence has no current project attribution.",
                strict=strict, required=sorted(set(required)), failures=failures,
                projects=[p for _, p in selected], runs=receipts)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--project", action="append", type=Path, default=[], help="Mod directory, repeatable")
    cli.add_argument("--criterion", action="append", default=[], help="Enable matching criteria across projects")
    cli.add_argument("--run", type=Path, action="append", default=[],
                     help="Verified run directory. Use alone for historical or combined scenarios")
    cli.add_argument("--require-event", action="append", default=[],
                     help="Require Events.Name or GameEvents.Name on every worker of each run")
    cli.add_argument("--strict", action="store_true",
                     help="Require --project, matched native deliveries for all subscriptions and no gaps")
    cli.add_argument("--output", type=Path, help="Create a new UTF-8 JSON file instead of printing JSON")
    args = cli.parse_args(argv)
    try:
        if args.output and any(args.output.resolve().is_relative_to(run.resolve()) for run in args.run):
            raise ValueError("Write the report outside all sealed run directories")
        report = coverage(args.project, args.criterion, args.run, args.require_event, args.strict)
        text = json.dumps(report, indent=2, ensure_ascii=False)
        if args.output:
            with args.output.open("x", encoding="utf-8") as out:
                print(text, file=out)
        elif hasattr(sys.stdout, "buffer"):
            sys.stdout.buffer.write((text + "\n").encode("utf-8"))
        else:
            print(text)
        return int(bool(report["failures"]))
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, ImportError,
            ET.ParseError, RuntimeError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
