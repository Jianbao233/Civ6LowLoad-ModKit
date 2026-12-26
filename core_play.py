"""One offline XP2 restore/turn trial on a trusted, hash-pinned archive.

Use a sealed pair of debug databases for the saved game. No client, live
profile, project DLL, Steam, Tuner, or network connection is needed.
"""
import argparse
from contextlib import closing, ExitStack
import datetime
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import time
import uuid

import psutil
import pywintypes
import win32api
import win32con
import win32job
import win32event

if __package__:
    from . import core_lab as lab, core_payload, exit_guard, profiles
else:
    import core_lab as lab
    import core_payload
    import exit_guard
    import profiles

MIB = 1 << 20
JOB_MIB = 4096
MAX_LOG = 64 * MIB
ICU = lab.EXE.parents[3] / "Base/Assets/Text/icudt56l.dat"
ICU_SHA = "02cfa347cf8e80e3d9ca925a8c3371db9a125c53234f3e1c03fc0eae4705153f"
LOCALIZATION = "DebugLocalization.sqlite"


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--snapshot", type=Path, required=True, help="offline debug database pair")
    parser.add_argument("--localization", type=Path, help="sealed localization database, default from --snapshot")
    parser.add_argument("--save", type=Path, required=True, help="trusted archived PC XP2 .Civ6Save")
    parser.add_argument("--expect-save-sha256", required=True, help="SHA-256 from archive provenance")
    parser.add_argument("--expect-turn", type=int, help="expected original turn")
    parser.add_argument("--workers", type=int, default=1, choices=range(1, 9),
                        help="independent simulations of the same save, sharing one controller")
    parser.add_argument("--turns", type=int, default=1, help="maximum consecutive advances before stopping")
    parser.add_argument("--until-victory", action="store_true",
                        help="require a native victory by the end of --turns")
    parser.add_argument("--timeout", type=int, default=900, help="worker wall clock limit in seconds (default 900)")
    core_payload.add_arguments(parser)
    args = parser.parse_args(argv)
    if args.bare_core and (args.gameplay or args.probe or args.interactive or args.plugin or args.info):
        parser.error("--bare-core cannot load any Lua, DLL or commands")
    if args.interactive and args.workers != 1:
        parser.error("--interactive requires one worker")
    if not re.fullmatch("[0-9a-fA-F]{64}", args.expect_save_sha256):
        parser.error("Expected a full SHA-256 of the archived save")
    if not 1 <= args.turns <= 100000:
        parser.error("--turns must be in 1..100000")
    if not 1 <= args.timeout <= 3600:
        parser.error("--timeout must be in 1..3600")
    return args


def command_status(event, sequence, turn):
    if (type(event.get("sequence")) is not int or event["sequence"] != sequence
            or type(event.get("turn")) is not int or event["turn"] < 1
            or (turn is not None and event["turn"] != turn)
            or type(event.get("ok")) is not bool or not isinstance(event.get("value"), str)):
        raise ValueError("Invalid command response or unexpected sequence/turn")


class ExtensionReceipt:
    """Cross-check the optional lifecycle without collecting Lua values or per-turn rows."""
    def __init__(self, config, initial_turn, ended):
        self.config = config
        self.initial_turn = initial_turn
        self.turn = None
        self.ended = ended
        self.ready = False
        self.victory = False
        self.gameplay = None
        self.plugin = None
        self.closed = False
        self.sequence = 0
        self.command_turn = None

    def accept(self, event):
        phase = event["phase"]
        if self.gameplay is not None and phase in ("command", "turn", "victory", "plugin_open", "plugin_turn", "plugin_close"):
            raise ValueError("Late event after Gameplay shutdown")
        if phase in ("restored", "fresh", "turn"):
            self.turn = event["turn"]
        elif phase == "victory":
            self.victory = True
        elif phase == "ready":
            self.ready = True
        elif phase in ("command", "gameplay", "plugin_open", "plugin_turn", "plugin_close"):
            if self.ready or self.turn is None:
                raise ValueError("Late extension event: " + phase)
            if phase == "command":
                if (not self.config.get("interactive") or self.victory
                        or (not self.sequence and self.turn != self.initial_turn)):
                    raise ValueError("Unexpected command prompt")
                command_status(event, self.sequence, self.turn)
                if not event["ok"]:
                    raise ValueError(f"Command {self.sequence} failed")
                self.sequence += 1
                self.command_turn = self.turn
            elif phase == "gameplay":
                fields = ("scripts", "probes", "native_events", "published", "callbacks")
                if self.config.get("congress"):
                    fields += ("filters", "queued_events")
                if (self.gameplay is not None or not self.config.get("hks")
                        or any(type(event.get(k)) is not int or event[k] < 0 for k in fields)
                        or any(event[k] != self.config[k] for k in ("scripts", "probes"))):
                    raise ValueError("Invalid Gameplay script receipt")
                self.gameplay = {key: event[key] for key in fields}
                self.gameplay["xp2_congress"] = bool(self.config.get("congress"))
                if self.config.get("congress"):
                    missing = event.get("unbridged")
                    if not isinstance(missing, str) or not re.fullmatch("[A-Za-z0-9_,]*", missing):
                        raise ValueError("Missing or invalid queued event coverage")
                    self.gameplay["unbridged_events"] = missing.split(",") if missing else []
                    counts = event.get("delivered")
                    if (not isinstance(counts, dict) or any(not re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", k)
                            or type(v) is not int or v <= 0 for k, v in counts.items())
                            or sum(counts.values()) != event["queued_events"]):
                        raise ValueError("Invalid native delivery counts")
                    self.gameplay["delivered"] = counts
                    if "notifications" in event:
                        named=event["notifications"]
                        if (not isinstance(named,dict) or any(not re.fullmatch("[A-Za-z0-9_]{1,255}",k)
                                or type(v) is not int or v<=0 for k,v in named.items())
                                or sum(named.values())!=event["native_events"]):
                            raise ValueError("Invalid native GameEvents counts")
                        self.gameplay["notifications"]=named
            else:
                self.plugin_event(event)

    def plugin_event(self, event):
        phase = event["phase"]
        digest = self.config.get("plugin_sha256")
        if not digest or self.closed:
            raise ValueError("Unexpected plugin event")
        if phase == "plugin_open":
            if (self.plugin is not None or self.turn != self.initial_turn or self.victory
                    or type(event.get("abi")) is not int or event["abi"] != 1
                    or event.get("sha256") != digest):
                raise ValueError("Plugin ABI or digest mismatch")
            self.plugin = dict(abi=1, sha256=digest, turns=0, evals=0)
            return
        if self.plugin is None or type(event.get("evals")) is not int or event["evals"] < 0:
            raise ValueError("Missing plugin open or invalid eval count")
        if phase == "plugin_turn":
            if (self.victory or type(event.get("turn")) is not int or type(event.get("result")) is not int
                    or event["turn"] != self.turn
                    or event["turn"] != self.initial_turn + self.plugin["turns"] + 1):
                raise ValueError("Invalid plugin turn")
            self.plugin["turns"] += 1
            self.plugin["evals"] += event["evals"]
            self.plugin["last_result"] = event["result"]
        elif (type(event.get("turns")) is not int or event["turns"] != self.plugin["turns"]
              or event["evals"] != self.plugin["evals"]):
            raise ValueError("Plugin close counter mismatch")
        else:
            self.closed = True

    def summary(self, advanced):
        result = {}
        if self.config.get("hks"):
            if self.gameplay is None:
                raise ValueError("Missing Gameplay script receipt")
            result["gameplay"] = self.gameplay
        if self.config.get("plugin_sha256"):
            if not self.closed or self.plugin["turns"] != advanced:
                raise ValueError("Incomplete plugin lifecycle")
            result["plugin"] = self.plugin
        if self.config.get("interactive"):
            if not self.sequence or (self.ended and self.command_turn != self.turn):
                raise ValueError("Incomplete interactive command sequence")
            result["commands"] = dict(last_sequence=self.sequence-1, last_turn=self.command_turn,
                                      end_requested=self.ended, ok=True)
        return result


def transitions(rows, receipt):
    """Verify required transitions in streaming order and reject failed gameplay events."""
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("phase"), str):
            raise ValueError("Malformed XP2 event")
        if row["phase"] == "stalled" or (row["phase"] == "auto" and row.get("human") != 0):
            raise ValueError("Stalled or incomplete native autoplay")
        receipt.accept(row)
        if row["phase"] in ("created", "lua", "db", "restored", "fresh", "turn", "victory", "ready", "closed"):
            yield row


def metrics(row):
    values = {}
    for field in ("private_mib", "working_mib"):
        value = row.get(field)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("Invalid XP2 memory sample")
        values[field] = value
    for field in ("cities", "units", "alive", "active", "human", "jobs"):
        if field in row:
            value = row[field]
            if type(value) is not int or value < 0:
                raise ValueError("Invalid XP2 counter: " + field)
            values[field] = value
    return values


def verify(rows, counts, save, turns, until_victory=False, extensions=None, ended=False):
    """An earlier native win can stop a run. A mere cap never proves victory."""
    config = extensions or {}
    fresh = config.get("fresh", False)
    if fresh:
        save = dict(save, turn=1, stream_bytes=0)
    receipt = ExtensionReceipt(config, save["turn"], ended)
    events = transitions(rows, receipt)

    def expect(phase):
        row = next(events, None)
        if not row or row["phase"] != phase:
            raise ValueError("Missing or misordered XP2 transition: " + phase)
        return row

    start = "fresh" if fresh else "restored"
    created, lua, db, restored = (expect(key) for key in ("created", "lua", "db", start))
    if (not isinstance(created["guid"], str) or created["guid"].lower() != lab.GUID or created["version"] != "1.0.0"
            or created["initialized"] is not False or lua.get("sum") != 45
            or lua.get("game") is not False or lua.get("map") is not False):
        raise ValueError("Unexpected XP2 context or initial Lua environment")
    if (db["initialized"] is not True or db["db_errors"] != 0
            or any(db[k] != v for k, v in counts.items())):
        raise ValueError("Worker database mismatch")
    for key in ("turn", "width", "height", "stream_bytes"):
        if type(restored.get(key)) is not int or restored[key] != save[key]:
            raise ValueError("Restore mismatch: " + key)
    if type(restored.get("consumed")) is not int or restored["consumed"] != save["stream_bytes"]:
        raise ValueError("Incomplete save stream consumption")
    first = last = metrics(restored)
    peak = first.copy()
    advanced = 0
    victory = None
    if ((restored.get("human", 0) > 1 and not config.get("take_seats"))
            or restored.get("team", -1) != -1):
        raise ValueError("Unsupported multiplayer or finished archive")
    for row in events:
        phase = row["phase"]
        if phase == "ready":
            break
        if victory is not None or phase not in ("turn", "victory"):
            raise ValueError("Duplicate or misordered XP2 transition: " + phase)
        if phase == "turn":
            advanced += 1
        if (advanced > turns or type(row.get("turn")) is not int
                or row["turn"] != save["turn"] + advanced):
            raise ValueError("Unexpected turn at step " + str(advanced))
        for key in ("width", "height", "stream_bytes", "consumed"):
            if key in row and (type(row[key]) is not int or row[key] != restored[key]):
                raise ValueError("Inconsistent game state: " + key)
        if row.get("human", 0) != (config.get("live_seats",2) if config.get("live") else 0):
            raise ValueError("Unexpected human player count")
        if row.get("jobs", 0) < last.get("jobs", 0):
            raise ValueError("Invalid job sequence")
        last = metrics(row)
        for key, value in last.items():
            peak[key] = max(peak.get(key, 0), value)
        if phase == "victory":
            for key in ("team", "victory_type"):
                if type(row.get(key)) is not int or row[key] < 0:
                    raise ValueError("Invalid native victory: " + key)
            if not isinstance(row.get("key"), str) or not re.fullmatch(r"VICTORY_[A-Z0-9_]{1,120}", row["key"]):
                raise ValueError("Invalid native victory key")
            victory = {k: row[k] for k in ("team", "victory_type", "turn", "key")}
    else:
        raise ValueError("Missing ready transition")
    closed = expect("closed")
    if (closed.get("initialized") is not False or next(events, None) is not None
            or closed.get("releases") != 1 or closed.get("cleanups") != 10):
        raise ValueError("Unconfirmed context shutdown")
    if victory is None:
        if advanced != turns and not (config.get("interactive") and ended):
            raise ValueError("Stopped before the requested turn limit")
        if until_victory:
            raise ValueError("Reached the turn limit without native victory")
    return dict(initial_turn=save["turn"], final_turn=save["turn"] + advanced,
                turns_advanced=advanced, victory=victory,
                initial=first, final=last, sampled_peak=peak, **receipt.summary(advanced))


def scratch(seats):
    # Do not evict other agents' archives when the workspace disk fills up.
    required=(seats*240+512)*1024**2
    for path in (lab.HERE/"runs", Path(os.environ["TEMP"])):
        if path.is_dir() and path.resolve()==path and shutil.disk_usage(path).free>=required:
            return path
    raise OSError("Insufficient scratch space for isolated XP2 copies")


def configure_job(job, seconds, memory_mib=JOB_MIB):
    key = win32job.JobObjectExtendedLimitInformation
    limits = win32job.QueryInformationJobObject(job, key)
    basic = limits["BasicLimitInformation"]
    basic["LimitFlags"] |= (win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY |
                            win32job.JOB_OBJECT_LIMIT_PROCESS_TIME |
                            win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS)
    basic["PerProcessUserTimeLimit"] = seconds * 10_000_000
    basic["ActiveProcessLimit"] = 1
    limits["ProcessMemoryLimit"] = memory_mib * MIB
    win32job.SetInformationJobObject(job, key, limits)


def read_events(log):
    with log.open("rb") as data:
        for line in data:
            yield json.loads(line)


def check_output(log, native, errors):
    try:
        size = log.stat().st_size
    except FileNotFoundError:
        size = 0
    if size + native.stat().st_size + errors.stat().st_size > MAX_LOG:
        raise ValueError("XP2 worker output limit")


class Cohort:
    """Hold live games at ready until all can be measured in the same interval."""

    def __init__(self, count):
        self.children = {}
        self.memory = {}
        self.lock = threading.Lock()
        self.gate = threading.Barrier(count, action=self.sample)

    def sample(self):
        # Every child is blocked on stdin with its Game still alive.
        host = sum(child.memory_info().private for child in self.children.values())
        parent = psutil.Process().memory_info().private
        self.memory = dict(workers=len(self.children), workers_private_mib=round(host/MIB, 2),
                           controller_private_mib=round(parent/MIB, 2),
                           total_private_mib=round((host + parent)/MIB, 2))

    def ready(self, process, timeout):
        with self.lock:
            self.children[process.pid] = process
        try:
            self.gate.wait(timeout=max(0, timeout))
        except threading.BrokenBarrierError:
            raise RuntimeError("Concurrent measurement aborted or timed out") from None


def pair_environment(broker):
    pair = getattr(broker, "pair_env", None)
    if pair is None:
        return {}
    keys = {"LLQA_PAIR_ROLE", "LLQA_PAIR_PORT", "LLQA_PAIR_NONCE"}
    if getattr(broker, "live", False):
        keys.add("LLQA_PAIR_LIVE")
        if getattr(broker,"retire",False):
            keys.add("LLQA_PAIR_RETIRE")
        if getattr(broker,"lab_seats",2)>2:
            keys.add("LLQA_PAIR_COUNT")
    if (not isinstance(pair, dict) or pair.keys() != keys
            or any(not isinstance(s, str) or not s or "\0" in s for s in pair.values())):
        raise ValueError("Invalid local pair environment")
    return {key: pair[key] for key in keys}


def command_bytes(record, remaining, paired=False,solo=False):
    """Allow one framed command from a broker. A raw shutdown handshake is never a command."""
    if type(record) is not bytes:
        raise ValueError("Expected encoded command bytes")
    if record == b"e\n":
        return 0
    if re.fullmatch(rb"a [1-9][0-9]{0,5}\n", record):
        count = int(record[2:-1])
        if count <= remaining:
            return count
    if (record.startswith(b"l ") and 5 <= len(record) <= 2*65536+3
            and len(record) % 2 and re.fullmatch(rb"l [0-9a-f]+\n", record)):
        raw = bytes.fromhex(record[2:-1].decode("ascii"))
        if raw.startswith(b"--d-solo") and not solo:
            raise ValueError("Reserved solo checkpoint")
        if raw.startswith((b"--wire ",b"--lab-",b"--d-checkpoint",b"--d-restore")) and not paired:
            raise ValueError("Reserved local pair command")
        if b"\0" not in raw and not raw.startswith(b"\x1b") and raw.decode("utf8").strip():
            return 0
    raise ValueError("Malformed or excessive interactive command")


def execute(command, folder, output, seconds, cohort=None, broker=None):
    """Bind our suspended child before the first instruction. Only this job can be closed."""
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "SystemDrive", "COMSPEC") if k in os.environ}
    env.update({k: str(folder) for k in ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP")})
    env["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32")
    pair = pair_environment(broker)
    env.update(pair)
    if getattr(broker,"lab_seed",None) is not None:
        env["LLQA_MAP_SEED"]=str(broker.lab_seed)
    sequence, expected, ended = 0, None, False
    remaining = int(command[2]) if broker is not None and command[1] == "--play" else 100000
    flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS | win32con.CREATE_SUSPENDED
    # Native XP2 writes arbitrary diagnostics (including non-JSON lines) to stdout.
    # Only the host opens this separate stream, after entering the restricted job.
    log = folder / "worker.log"
    if log.exists():
        raise ValueError("Worker event log already exists")
    native = output / "native.log"
    errors = output / "stderr.log"
    with closing(exit_guard.owned_job()) as job, native.open("xb") as stdout, errors.open("xb") as stderr:
        configure_job(job, seconds, getattr(broker,"job_mib",JOB_MIB))
        wake=None
        last_live_ns=None
        if broker is not None:
            # An auto-reset notification shortens the command round trip. The log
            # remains the only data channel and the timeout handles old workers.
            env["LLQA_WAKE"]="Local\\XP2-"+uuid.uuid4().hex
            wake=win32event.CreateEvent(None,False,False,env["LLQA_WAKE"])
        child = subprocess.Popen(command, cwd=folder, env=env, creationflags=flags,
                                 stdin=subprocess.PIPE, stdout=stdout, stderr=stderr)
        start = time.monotonic()
        phase = None
        peak_working = combined_private = 0
        controller = psutil.Process()
        try:
            rights = win32con.PROCESS_SET_QUOTA | win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_TERMINATE
            with closing(win32api.OpenProcess(rights, False, child.pid)) as handle:
                exit_guard.bind(job, handle)
            proc = psutil.Process(child.pid)
            ready = None
            next_sample = start
            profile = getattr(broker, "cpu_limit", None)
            if profile:
                proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
                inherited=proc.cpu_affinity()
                proc.cpu_affinity(inherited[-profile:])
                profiles.record(output/"schedule.json",dict(pid=proc.pid,cpus=proc.cpu_affinity(),priority=int(proc.nice()),started_ns=time.perf_counter_ns()))
            # Large tables must finish staging all DLL/database copies before
            # starting the guest handshakes. Do not extend the wire deadline.
            if getattr(broker,"prepared",None) is not None:
                broker.prepared.wait()
            proc.resume()
            monitor = None
            with ExitStack() as stack, (output/"memory.jsonl").open("x", encoding="utf8", buffering=1) as samples:
                while child.poll() is None:
                    last_live_ns=time.perf_counter_ns()
                    now = time.monotonic()
                    if cohort is not None and cohort.gate.broken:
                        raise RuntimeError("Another worker failed")
                    if now - start > seconds:
                        raise TimeoutError("XP2 worker wall clock limit")
                    if now >= next_sample:
                        next_sample = now + .1
                        try:
                            mem = proc.memory_info()
                        except psutil.NoSuchProcess:
                            break
                        peak_working = max(peak_working, mem.peak_wset)
                        combined = mem.private + controller.memory_info().private
                        combined_private = max(combined_private, combined)
                        print(json.dumps(dict(elapsed_s=round(now-start, 3), last_phase=phase,
                                              combined_private_mib=round(combined/MIB, 2),
                                              private_mib=round(mem.private/MIB, 2),
                                              working_mib=round(mem.rss/MIB, 2),
                                              peak_private_mib=round(mem.peak_pagefile/MIB, 2),
                                              peak_working_mib=round(mem.peak_wset/MIB, 2))),
                              file=samples)
                    check_output(log, native, errors)
                    if monitor is None:
                        try:
                            monitor = stack.enter_context(log.open("rb"))
                        except FileNotFoundError:
                            time.sleep(.025)
                            continue
                    pos = monitor.tell()
                    line = monitor.readline(MIB)
                    if len(line) == MIB:
                        raise ValueError("Oversized XP2 event")
                    if not line.endswith(b"\n"):
                        monitor.seek(pos)
                        if wake is None:
                            time.sleep(.025)
                        else:
                            win32event.WaitForSingleObject(wake,25)
                        continue
                    event = json.loads(line)
                    if not isinstance(event, dict) or not isinstance(event.get("phase"), str):
                        raise ValueError("Malformed XP2 event")
                    phase = event["phase"]
                    if phase == "command":
                        if broker is None or ready is not None or ended or not remaining:
                            raise ValueError("Unexpected interactive command")
                        command_status(event, sequence, expected)
                        record = broker(event.copy())
                        if time.monotonic() - start > seconds:
                            raise TimeoutError("XP2 worker wall clock limit")
                        count = command_bytes(record, remaining, paired=bool(pair),solo=getattr(broker,"solo",False))
                        ended = record == b"e\n"
                        if not event["ok"] and not ended:
                            raise ValueError(f"Command {sequence} failed")
                        sequence += 1
                        expected = event["turn"] + count
                        remaining -= count
                        child.stdin.write(record)
                        child.stdin.flush()
                    elif phase == "ready":
                        if ready is not None:
                            raise ValueError("Repeated worker ready signal")
                        ready = lab.measure(child, folder.parent / "runtime")
                        metrics(ready)
                        ready["peak_working_mib"] = round(proc.memory_info().peak_wset / MIB, 2)
                        parent = controller.memory_info()
                        combined_private = max(combined_private, parent.private + proc.memory_info().private)
                        ready["controller_at_ready"] = dict(
                            private_mib=round(parent.private / MIB, 2), working_mib=round(parent.rss / MIB, 2),
                            peak_private_mib=round(parent.peak_pagefile / MIB, 2),
                            peak_working_mib=round(parent.peak_wset / MIB, 2))
                        live_cohort=getattr(broker, "live_cohort", None) or cohort
                        if live_cohort is not None:
                            live_cohort.ready(proc, seconds - (time.monotonic() - start))
                        child.stdin.write(b"q\n")
                        child.stdin.flush()
            child.wait(timeout=5)
            if child.returncode or ready is None:
                raise RuntimeError(f"XP2 worker exited {child.returncode} (ready={ready is not None})")
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
            child.stdin.close()
            if log.exists():
                destination = output / "worker.log"
                if log.drive != destination.drive:
                    with log.open("rb") as src, destination.open("xb") as dst:
                        shutil.copyfileobj(src,dst)
                    if file_sha(log)!=file_sha(destination):
                        raise RuntimeError("Cross-volume log copy failed")
                    log=destination
                else:
                    log=log.rename(destination)
            job_info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
            summary = dict(sampled_pair_peak_private_mib=round(combined_private / MIB, 2),
                           job_peak_private_mib=round(job_info["PeakProcessMemoryUsed"] / MIB, 2),
                           elapsed_s=round(time.monotonic()-start, 3))
            if wake is not None:
                wake.Close()
            profiles.record(output / "process.json", dict(**summary, exit_code=child.returncode,last_live_ns=last_live_ns,
                            sampled_peak_working_mib=round(peak_working/MIB, 2) if peak_working else None,
                            last_monitored_phase=phase))
            check_output(log, native, errors)
        ready.update(summary)
        if broker is not None:
            ready["command_end"] = ended
    return read_events(log), ready


file_sha = lab.file_sha


def localization(path, forbidden):
    src = path.resolve(strict=True)
    if (path.is_symlink() or not src.is_file() or any(src.is_relative_to(root.resolve()) for root in forbidden)
            or any(Path(str(src) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))):
        raise ValueError("Use a sealed offline localization snapshot")
    digest = file_sha(src)
    with closing(sqlite3.connect(src.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if (db.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                or not db.execute("SELECT 1 FROM LocalizedText LIMIT 1").fetchone()):
            raise ValueError("Invalid localization snapshot")
    return src, digest


def check_definitions(gameplay, names, effects):
    """Reject known-incomplete AI databases before starting XP2."""
    if not names:
        raise ValueError("No recognized leader configuration in archive")
    with closing(sqlite3.connect(gameplay.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        missing = set(names).difference(r[0] for r in db.execute("SELECT LeaderType FROM Leaders"))
        missing_effects = [key for key in effects if not db.execute(
            "SELECT 1 FROM GovernorPromotionModifiers g JOIN Modifiers m ON g.ModifierId=m.ModifierId "
            "WHERE g.ModifierId=? LIMIT 1", (key,)).fetchone()]
    if missing:
        raise ValueError("Missing gameplay leaders: " + ", ".join(sorted(missing)[:8]))
    if missing_effects:
        raise ValueError("Missing governor effects: " + ", ".join(missing_effects[:8]))


def victory_key(gameplay, index):
    """Resolve the native zero-based index using the exact database loaded by this worker."""
    with closing(sqlite3.connect(gameplay.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        row = db.execute("SELECT VictoryType FROM Victories ORDER BY rowid LIMIT 1 OFFSET ?", (index,)).fetchone()
    if not row or not isinstance(row[0], str) or not row[0].strip():
        raise ValueError("Unknown victory type in the gameplay snapshot")
    return row[0]


def source_hashes():
    names = {"compat_receipt.py", "compat_runtime.py", "compat_data.py", "core_lab.cpp", "core_lab_save.py", "core_lab.py", "core_play.py",
             "core_info.py", "core_payload.py", "core_runtime.lua", "installation.py", "profiles.py", "exit_guard.py", "twin_guard.py"}
    for pattern in ("core_*.inl", "core_*.h", "core_fresh.py", "core_commands.py"):
        names.update(path.name for path in lab.HERE.glob(pattern))
    return {name: file_sha(lab.HERE / name) for name in sorted(names)}


def trial(args, output, base, broker=None):
    if args.interactive != (broker is not None) or (args.interactive and (args.workers != 1 or not callable(broker))):
        raise ValueError("Interactive mode requires core_commands.py or an explicit single-worker broker")
    forbidden = [Path(os.environ["LOCALAPPDATA"]) / "Firaxis Games", lab.EXE.parents[3],
                 Path.home() / "Documents/My Games/Sid Meier's Civilization VI"]
    save, stream = lab.read_save(args.save, lab.GUID, forbidden, args.expect_turn, args.expect_save_sha256)
    if getattr(args,"solo_stream",None):
        if not args.interactive or args.fresh or args.take_seats or args.workers!=1:
            raise ValueError("Unexpected single world restore")
        import solo_world
        save,stream=solo_world.restore(save,*args.solo_stream)
    source = base / "save-source.bin"
    mapped = base / "save-stream.bin"
    if not args.fresh:
        mapped.write_bytes(stream)
    del stream
    shutil.copyfile(args.save, source)
    if file_sha(source) != save["sha256"] or (not args.fresh and file_sha(mapped) != save["stream_sha256"]):
        raise ValueError("Archived save changed during copying")
    if any(args.snapshot.resolve().is_relative_to(root.resolve()) for root in forbidden):
        raise ValueError("Use archived database snapshots")
    dbs, counts = lab.snapshot(args.snapshot)
    check_definitions(args.snapshot / "DebugGameplay.sqlite", save["leader_keys"], save["governor_modifiers"])
    loc, loc_hash = localization(args.localization or args.snapshot / LOCALIZATION, forbidden)
    sources = source_hashes()
    shared_host = getattr(broker, "compiled_host", None)
    if shared_host is None:
        exe = lab.build(base)
    else:
        exe, digest = shared_host
        if exe.name!="core_lab.exe" or file_sha(exe)!=digest:
            raise ValueError("Shared build changed")
        lab.copy_checked(exe,base,digest)
        exe=base/exe.name
    # Only the two potentially writable databases are private per game. All
    # binaries and read-only input files live in this trial's temporary root.
    runtime = base / "runtime"
    runtime.mkdir()
    extensions = core_payload.prepare(args, base, save)
    if getattr(broker,"live",False):
        extensions["live"] = True
        if getattr(broker,"lab_seats",2)>2:
            extensions["live_seats"] = broker.lab_seats
    if source_hashes() != sources:
        raise ValueError("Host sources changed during compilation or staging")
    common = lab.PINNED | {ICU: ICU_SHA, exe: file_sha(exe)}
    for path, digest in common.items():
        lab.copy_checked(path, runtime, digest)
    shutil.copyfile(loc, runtime / LOCALIZATION)
    if file_sha(runtime / LOCALIZATION) != loc_hash:
        raise ValueError("Localization snapshot changed during copying")
    inputs = {runtime / p.name: digest for p, digest in common.items()}
    inputs.update({source: save["sha256"], runtime / LOCALIZATION: loc_hash})
    if not args.fresh:
        inputs[mapped] = save["stream_sha256"]
    inputs.update({base / name: sha for name, sha in extensions.get("hashes", {}).items()})
    profiles.record(output / "inputs.json", dict(
        hashes={p.name: v for p, v in (common | dbs).items()} | {LOCALIZATION: loc_hash}, save=save,
        counts=counts, turns=args.turns, workers=args.workers, sources=sources, job_limit_mib=getattr(broker,"job_mib",JOB_MIB),
        timeout_s=args.timeout, until_victory=args.until_victory, extensions=extensions))
    command = [str(runtime / exe.name), "--play", str(args.turns), "--snapshot"]
    cohort = Cohort(args.workers) if args.workers > 1 else None
    tasks = []
    for index in range(args.workers):
        folder = base / str(index)
        folder.mkdir()
        logs = output if cohort is None else output / f"worker-{index}"
        if cohort is not None:
            logs.mkdir()
        for path, digest in dbs.items():
            lab.copy_checked(path, folder, digest)
            inputs[folder / path.name] = digest
        tasks.append((folder, logs))

    def run_one(task):
        folder, logs = task
        try:
            rows, memory = execute(command, folder, logs, args.timeout, cohort, broker=broker)
            summary = verify(rows, counts, save, args.turns, args.until_victory, extensions,
                             ended=memory.pop("command_end", False))
            # Core-only runs cannot satisfy client-side DLL requirements.
            if summary["victory"] is not None:
                win = summary["victory"]
                if win["key"] != victory_key(folder / "DebugGameplay.sqlite", win["victory_type"]):
                    raise ValueError("Native victory key differs from the gameplay snapshot")
            return dict(events_file=(logs / "worker.log").relative_to(output).as_posix(), memory=memory,
                        exit_code=0, **summary)
        except BaseException:
            if cohort is not None:
                cohort.gate.abort()
            raise

    if cohort is None:
        result = run_one(tasks[0])
    else:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            workers = list(pool.map(run_one, tasks))
        result = dict(workers=workers, concurrent=cohort.memory, exit_code=0)
    if any(file_sha(p) != digest for p, digest in inputs.items()):
        raise ValueError("Worker changed private inputs")
    return dict(copies_verified=True, save_restored=not args.fresh, fresh=args.fresh,
                scope="offline_xp2_interactive" if args.interactive else "offline_xp2_autoplay",
                project_scripts=bool(args.gameplay), mod_parity_verified=False,
                game_started=True, **result)


def main(argv=None, broker=None):
    args = parse(argv)
    output = lab.HERE / "runs" / ("play-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6])
    output.mkdir(parents=True)
    print(output, flush=True)
    try:
        with tempfile.TemporaryDirectory(dir=scratch(args.workers),prefix="llqa-play-") as work:
            result = trial(args, output, Path(work), broker=broker)
        if broker is not None:
            broker.verify_result(result)
        profiles.record(output / "results.json", result)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, sqlite3.Error,
            subprocess.SubprocessError, psutil.Error, pywintypes.error) as exc:
        private = isinstance(exc, (OSError, subprocess.SubprocessError)) and not isinstance(exc, TimeoutError)
        reason = type(exc).__name__ if private else str(exc)
        profiles.record(output / "failure.json", dict(reason=reason, verified=False))
        print("BLOCKED", reason, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
