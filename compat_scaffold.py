"""Draft a local one-turn Gameplay test. Never execute the mod or launch the game."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile
import xml.etree.ElementTree as ET

import compat_coverage


HERE = Path(__file__).resolve().parent
DBS = ("DebugConfiguration.sqlite", "DebugGameplay.sqlite", "DebugLocalization.sqlite")
FIRST_GAME = ("Use a trusted local Gathering Storm Hot Seat Duel with two humans on separate "
              "teams. Save manually on turn 1 and exit normally. Supply matching offline "
              "DebugConfiguration.sqlite, DebugGameplay.sqlite and DebugLocalization.sqlite. "
              "Run doctor --build, saves, prepare --auto, then smoke. Check every exit code.")
LIMITS = [
    "Draft only. No SQL or Lua executed. Confirm the expected effect and add a negative control.",
    "Only directly enabled InGame database and Gameplay actions. Check dependencies, conditions, "
    "dynamic calls, includes and unbridged events separately.",
    "Turn progression, table visibility and matching watches alone cannot prove a mod effect.",
    "Client loading, UI, art, platform multiplayer and native plugins remain untested.",
]


def local(path):
    """Require an existing local path with no symlink or Windows reparse point."""
    if path.drive.startswith("\\"):
        raise ValueError("Use a local path")
    path = path.absolute()
    for part in reversed((path, *path.parents)):
        if getattr(part.lstat(), "st_file_attributes", 0) & 1024 or part.is_symlink():
            raise ValueError("Linked paths are not supported")
    return path.resolve(strict=True)


def read_json(path):
    path = local(path)
    if not path.is_file() or path.stat().st_size > 1024**2:
        raise ValueError("Invalid local metadata")
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError("Expected a local JSON object")
    return data


def archive_hint(archive, community):
    """Look at local metadata only. The runner still has to verify all inputs."""
    if archive is None and not community:
        return {"status": "runner_default_unchecked"}
    reason = "no_duel_selection"
    try:
        if archive is None:
            name = read_json(HERE / "runs/duel.json").get("archive")
            reason = "invalid_duel_selection"
            if not isinstance(name, str) or not re.fullmatch(r"save-[a-z0-9_]+", name):
                raise ValueError("Invalid local selection")
            archive = HERE / "runs" / name
        reason = "missing_or_invalid_archive_metadata"
        folder = local(archive)
        data = read_json(folder / "archive.json")
        reason = "expected_turn_one_duel"
        if (community and data.get("schema") != "xp2-duel-v1") or type(data.get("turn")) is not int or data["turn"] != 1:
            raise ValueError("Expected a T1 Duel archive")
        reason = "invalid_archive_file_list"
        names = [row["name"] for row in data["files"]]
        save, = [name for name in names if name.endswith(".Civ6Save")]
        if (len(names) != 4 or set(names) != {*DBS, save} or Path(save).name != save
                or ":" in save or "\\" in save or Path(save).is_reserved()):
            raise ValueError("Invalid local archive file list")
        for name in (*DBS, save):
            reason = "missing_or_unsafe_" + (name if name in DBS else "save")
            if not local(folder / name).is_file():
                raise ValueError("Incomplete local archive")
    except (OSError, KeyError, TypeError, AttributeError, ValueError):
        return {"status": "missing_or_invalid", "reason": reason, "next": FIRST_GAME if community else
                "Supply a trusted T1 Duel archive and matching offline databases via --archive."}
    return {"status": "present_unverified", "folder": argument(folder)}


def argument(path):
    value = str(path.relative_to(HERE) if path.is_relative_to(HERE) else path)
    return "./" + value if value.startswith("-") else value


def writes(source):
    """Literal Game-level keys only. Concatenation and escaped strings are ambiguous."""
    tokens = compat_coverage.tokenize(source)
    for i in range(len(tokens) - 5):
        if tokens[i].text != "Game" or (i and tokens[i - 1].text in (".", ":")):
            continue
        if [t.text for t in tokens[i + 1:i + 4]] != [":", "SetProperty", "("]:
            continue
        key = tokens[i + 4].literal
        if key and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}", key) and tokens[i + 5].text == ",":
            is_turn = [t.text for t in tokens[i + 6:i + 12]] == ["Game", ".", "GetCurrentGameTurn", "(", ")", ")"]
            yield key, tokens[i].line, is_turn


def first_table(file, source):
    """Only propose literal table names. Never copy SQL or XML values into Lua."""
    if file.lower().endswith(".xml"):
        if "<!DOCTYPE" in source.upper() or "\0" in source:
            raise ValueError("Unsafe database XML")
        doc = ET.fromstring(source)
        if doc.tag in ("GameInfo", "GameData") and len(doc) and re.fullmatch(r"[a-zA-Z_]\w{0,127}", doc[0].tag, re.ASCII):
            return doc[0].tag
    elif file.lower().endswith(".sql"):
        # Deliberately narrow. Skip complex statements instead of simulating SQLite.
        match = re.match(r"\s*(?:CREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?|"
                         r"(?:INSERT(?:\s+OR\s+\w+)?|REPLACE)\s+INTO|UPDATE|DELETE\s+FROM)"
                         r"\s+([a-zA-Z_]\w{0,127})(?=\s|\()", source, re.I | re.ASCII)
        if match:
            return match[1]
    return None


def propose(project, report):
    steps = [dict(name="turn-start", code="return Game.GetCurrentGameTurn()", expected="1"),
             dict(name="turn-next", after=1, code="return Game.GetCurrentGameTurn()", expected="2")]
    watches = {}
    tables = {}
    for row in report["actions"]:
        if not row["enabled"]:
            continue
        file = row["file"]
        raw = (project / file).read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["sha256"]:
            raise ValueError("Project changed during analysis")
        source = raw.decode("utf-8-sig")
        if row["action"] == "AddGameplayScripts":
            for key, line, is_turn in writes(source):
                expr = "return Game:GetProperty('" + key + "')"
                expr += "==Game.GetCurrentGameTurn()" if is_turn else "~=nil"
                watches.setdefault(key, dict(key=key, file=file, line=line,
                    candidate=dict(name="property-" + str(len(watches) + 1), after=1, code=expr, expected="true")))
        elif row["action"] == "UpdateDatabase":
            table = first_table(file, source)
            if table:
                tables.setdefault(table, file)
    for i, table in enumerate(list(tables)[:3], 1):
        steps.append(dict(name=f"table-{i}", code=f"return GameInfo['{table}']~=nil", expected="true"))
    return steps, list(watches.values()), [dict(name=name, file=file) for name, file in tables.items()]


def commands(runner, project, criteria, scenario, archive, watches, events):
    common = ["-B", runner]
    project_args = ["--project", argument(project), *("--criterion=" + c for c in criteria)]
    run = [*common, "run", *project_args, "--scenario", argument(scenario),
           "--players", "2", "--turns", "1", "--cpus", "2", "--state-detail"]
    # Omit --archive for an automatic selection so community.py revalidates it.
    if archive is not None:
        run.extend(["--archive", archive])
    for watch in watches[:3]:
        run.extend(["--watch", watch["key"]])
    if any(event["name"] == "GameEvents.OnGameTurnStarted" for event in events):
        run.extend(["--require-event", "GameEvents.OnGameTurnStarted"])
    result = dict(inspect=[*common, "inspect", *project_args], run=run,
                  verify=[*common, "verify", "<batch-directory>"])
    if runner == "community.py":
        result["first_run"] = [[*common, *args] for args in
                               (("doctor", "--build"), ("saves",), ("prepare", "--auto"), ("smoke",))]
    return result


def guide(folder, community):
    setup = """首次使用先在仓库根按 AGENTS.md 配置环境。用本人的风云变幻热座决斗档，两名真人分队，
手动保存第 1 回合并正常退出，确认三份离线调试数据库都已生成。依次检查 doctor --build、
saves、prepare --auto 和 smoke。指定归档无效时请修正后重新生成。""" if community else (
        "先根据 AGENTS.md 核对默认归档，或用 --archive 指定配套的双人首回合归档。")
    return f"""# 项目自测草稿

只生成了测试输入。计划和命令含本地路径，请留在本机。先确认项目和所有依赖都可信。

{setup}

在仓库根用配置好的 Python 执行下面的 PowerShell 命令。逐条检查退出码。
plan.json 的 commands 保存解释器之后的参数数组，路径和条件按原样传递。

~~~powershell
$py = if (Test-Path .\\.venv\\Scripts\\python.exe) {{ '.\\.venv\\Scripts\\python.exe' }} else {{ 'python' }}
$plan = Get-Content -Raw -Encoding UTF8 'runs/{folder.name}/plan.json' | ConvertFrom-Json
$check = $plan.commands.inspect
& $py @check
if ($LASTEXITCODE -ne 0) {{ throw 'inspect failed' }}
~~~

确认启用的脚本和数据库动作，查看 plan.json 里的 watches、events 和 tables。
按触发条件选取候选断言，确认 expected 后把 candidate 追加到 scenario.json。
表可访问只说明视图可用，需补能区分改动前后的行、字段与值。观察属性一致也可能两边都为空。
只对会触发且已接通的事件加 --require-event，并单独核对业务效果。

~~~powershell
$run = $plan.commands.run
$lines = @(& $py @run)
$lines
if ($LASTEXITCODE -ne 0 -or !$lines.Count) {{ throw 'run failed' }}
$verify = $plan.commands.verify
$verify[-1] = $lines[0]
& $py @verify
if ($LASTEXITCODE -ne 0) {{ throw 'verify failed' }}
~~~

verify 使用 run 首行输出的本批目录。检查 project.json、observations.json、results.json
和未接通事件。再用错误期望做一次反例，保留失败回执。
这里只检查双端离线 Gameplay。客户端加载、前端、画面、正式插件与真实联机均需另验。
"""


def scaffold(project, criteria=(), archive=None):
    project = local(project)
    runs = HERE / "runs"
    if runs.is_relative_to(project):
        raise ValueError("Output must stay outside the project")
    if runs.exists() or runs.is_symlink():
        local(runs)
    report = compat_coverage.inspect(project, criteria)
    steps, watches, tables = propose(project, report)
    community = (HERE / "community.py").is_file()
    runner = "community.py" if community else "d_lab.py"
    hint = archive_hint(archive, community)
    if archive is not None and "folder" not in hint:
        raise ValueError("Invalid --archive (" + hint["reason"] + "). " + hint["next"])
    pinned = hint["folder"] if archive is not None else None
    runs.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=local(runs), prefix="scaffold-"))
    scenario = folder / "scenario.json"
    events = report["events"]
    plan = dict(status="DRAFT", mod=report["mod"], version=report["version"], manifest=report["manifest"],
                actions=report["actions"], criteria=report["criteria"], available_criteria=report["available_criteria"],
                archive=hint, watches=watches, tables=tables,
                events=events, uncertain=report.get("uncertain", []), untested=LIMITS,
                commands=commands(runner, project, criteria, scenario, pinned, watches, events))
    for path, data in ((scenario, steps), (folder / "plan.json", plan)):
        with path.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    with (folder / "README.md").open("x", encoding="utf-8") as stream:
        stream.write(guide(folder, community))
    return dict(status="DRAFT", plan=argument(folder / "plan.json"), scenario=argument(scenario),
                guide=argument(folder / "README.md"), archive=hint, project_tested=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--criterion", action="append", default=[], help="Explicit action condition, repeatable")
    parser.add_argument("--archive", type=Path, help="Pin a local T1 Duel archive in the suggested run")
    args = parser.parse_args(argv)
    try:
        result = scaffold(args.project, args.criterion, args.archive)
    except (OSError, ValueError, KeyError, ET.ParseError) as err:
        print(json.dumps(dict(status="ERROR", message=str(err), project_tested=False)))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
