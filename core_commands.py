"""Drive one restored XP2 worker with local JSON lines. Use only trusted Lua.

Pass the usual core_play.py arguments, including --save, --snapshot,
--expect-save-sha256 and a total --turns budget. No client or socket is used.
Read one "command" event before sending each request. Sequence 0 indicates
the restored session. Further events acknowledge one completed command each.
With --turns 2 this sequence ends after just one advance.

    {"op":"lua","code":"return 6 * 7"}
    {"op":"advance","turns":1}
    {"op":"end"}

A victory, the turn cap or end produces a final "finished" line instead of
another prompt. An unsuccessful command is reported and stops the session.
For deterministic replay use --commands FILE with one request per UTF-8 line.
"""
import argparse
from contextlib import redirect_stdout
import io
import json
import math
from pathlib import Path
import queue
import sys
import threading
import time

if __package__:
    from . import core_play as play
else:
    import core_play as play

MAX_LUA = 64 * 1024
MAX_LINE = 6 * MAX_LUA + 1024   # A single byte can be escaped as \u00xx.


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    parser.add_argument("--commands", type=Path, help="trusted local UTF-8 JSONL requests instead of stdin")
    parser.add_argument("--command-timeout", type=float, default=30,
                        help="seconds to wait for each request, bounded by --timeout (default 30)")
    options, forwarded = parser.parse_known_args(argv)
    if not math.isfinite(options.command_timeout) or options.command_timeout <= 0:
        parser.error("--command-timeout must be positive and finite")
    if any(arg.startswith("--") and "--interactive".startswith(arg.split("=")[0]) for arg in forwarded):
        parser.error("--interactive is supplied by this controller")
    core = play.parse(forwarded)
    if core.bare_core:
        parser.error("Commands require Gameplay Lua")
    if core.workers != 1:
        parser.error("The command controller accepts only one worker")
    return options, core, forwarded + ["--interactive"]


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Repeated request field")
    return obj


def encode(line, remaining, first=False):
    """Decode a bounded JSON line into one unambiguous native stdin record."""
    if not line:
        raise ValueError("EOF while waiting for a command. Send end to finish early")
    if len(line) > MAX_LINE:
        raise ValueError("Oversized command line")
    try:
        text = line.decode("utf-8-sig" if first else "utf-8")
        req = json.loads(text, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        raise ValueError("Invalid UTF-8 JSON command") from None
    if not isinstance(req, dict):
        raise ValueError("Expected a command object")
    op = req.get("op")
    if op == "lua" and set(req) == {"op", "code"}:
        code = req["code"]
        if not isinstance(code, str) or not code.strip() or "\x00" in code or code.startswith("\x1b"):
            raise ValueError("Expected nonempty Lua source without NUL")
        try:
            raw = code.encode("utf-8")
        except UnicodeError:
            raise ValueError("Invalid UTF-8 Lua") from None
        if len(raw) > MAX_LUA:
            raise ValueError("Lua exceeds 64 KiB")
        return b"l " + raw.hex().encode("ascii") + b"\n", 0
    if op == "advance" and set(req) == {"op", "turns"}:
        count = req["turns"]
        if type(count) is not int or not 1 <= count <= remaining:
            raise ValueError("Advance outside remaining turn budget")
        return f"a {count}\n".encode("ascii"), count
    if op == "end" and set(req) == {"op"}:
        return b"e\n", 0
    raise ValueError("Unknown command or unexpected request fields")


def emit(sink, event):
    print(json.dumps(event, ensure_ascii=True, allow_nan=False, separators=(",", ":")), file=sink, flush=True)


def read_request(source, seconds):
    """A partially delivered stdin line must never keep the job alive indefinitely."""
    reply = queue.Queue(maxsize=1)

    def receive():
        try:
            reply.put(source.readline(MAX_LINE + 1))
        except (OSError, ValueError):
            reply.put(None)

    threading.Thread(target=receive, daemon=True, name="xp2-stdin").start()
    try:
        line = reply.get(timeout=seconds)
    except queue.Empty:
        raise TimeoutError("Command input timeout") from None
    if line is None:
        raise ValueError("Cannot read command input")
    return line


class Broker:
    def __init__(self, core, command_timeout, source, sink, *, replay=False):
        self.replay = replay
        self.source = source
        self.sink = sink
        self.deadline = time.monotonic() + core.timeout
        self.command_timeout = command_timeout
        self.expected_turn = 1 if core.fresh else core.expect_turn
        self.remaining = core.turns
        self.sequence = 0
        self.ended = False
        self.failure = None

    def __call__(self, event):
        try:
            return self.exchange(event)
        except (ValueError, TimeoutError) as exc:
            self.failure = str(exc)
            raise

    def exchange(self, event):
        if self.ended or self.remaining == 0 or not isinstance(event, dict) or event.get("phase") != "command":
            raise ValueError("Unexpected command response")
        play.command_status(event, self.sequence, self.expected_turn)
        emit(self.sink, event)
        if not event["ok"]:
            self.failure = f"Command {self.sequence} failed"
            self.ended = True
            return b"e\n"
        seconds = min(self.command_timeout, self.deadline - time.monotonic())
        if seconds <= 0:
            raise TimeoutError("Session timeout")
        line = read_request(self.source, seconds)
        if time.monotonic() >= self.deadline:
            raise TimeoutError("Session timeout")
        data, count = encode(line, self.remaining, self.sequence == 0)
        self.remaining -= count
        self.sequence += 1
        self.expected_turn = event["turn"] + count
        self.ended = data == b"e\n"
        return data

    def verify_result(self, result):
        """Reject an incomplete replay before the core writes a success artifact."""
        error = self.failure
        if not isinstance(result, dict) or not self.sequence:
            error = error or "Incomplete interactive session"
        elif not result.get("victory"):
            if not self.ended and self.remaining:
                error = error or "Missing command response"
            if result.get("final_turn") != self.expected_turn:
                error = error or "Final turn disagrees with command sequence"
        if not error and self.replay and self.source.read(1):
            error = "Replay contains unexecuted commands"
        if error:
            self.failure = error
            raise ValueError(error)


def drive(core, forwarded, options, source, sink):
    # Keep the core's path and human-oriented summary off the JSONL protocol.
    transcript = io.StringIO()
    broker = Broker(core, options.command_timeout, source, sink, replay=bool(options.commands))
    with redirect_stdout(transcript):
        code = play.main(forwarded, broker=broker)
    lines = transcript.getvalue().splitlines()
    output = lines[0] if lines else None
    result = None
    failure = broker.failure
    if not code:
        if len(lines) != 2:
            raise ValueError("Missing core trial summary")
        result = json.loads(lines[1])
    return dict(phase="finished", ok=code == 0, exit_code=code, output=output, result=result,
                reason=failure or ("Core trial failed" if code else None))


def main(argv=None):
    sink = sys.stdout
    try:
        options, core, forwarded = parse(argv)
        if options.commands:
            if not options.commands.is_file():
                raise ValueError("Expected a local command file")
            with options.commands.open("rb") as source:
                final = drive(core, forwarded, options, source, sink)
        else:
            # A blocked daemon must not hold sys.stdin's shared buffer lock at shutdown.
            source = open(sys.stdin.fileno(), "rb", closefd=False)
            final = drive(core, forwarded, options, source, sink)
    except SystemExit as exc:
        if not exc.code:
            return 0
        final = dict(phase="finished", ok=False, exit_code=exc.code, reason="Invalid arguments")
    except (OSError, ValueError, RuntimeError) as exc:
        reason = type(exc).__name__ if isinstance(exc, OSError) and not isinstance(exc, TimeoutError) else str(exc)
        final = dict(phase="finished", ok=False, exit_code=3, reason=reason)
    emit(sink, final)
    return final["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
