"""Read-only capacity advice and timing for selected, verified D queue tasks."""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re
from statistics import median
import sys

import psutil

import d_freeze
import d_lab
import d_queue
import d_report


def budget(players, restart, available, headroom, state, pending, allowed, retail, playing):
    """Estimate additional batches under current limits and default profile limits."""
    if restart and players != 2:
        raise ValueError("Guest replacement requires two players")
    seats = players + int(restart)
    cost = d_lab.estimate(seats)
    protect = playing or retail or state.get("profile") == "play"
    running = state.get("running", [])
    reserved = sum(job["reserved_mib"] for job in running)

    def fit(slots, guarded=protect):
        return sum(d_queue.admit(seats, available, headroom, reserved + i * cost, guarded)
                   for i in range(slots))

    profiles = {}
    for name, limit in d_queue.PROFILES.items():
        cpus = min(limit, allowed)
        slots = min(cpus, 4 if name == "night" else 2)
        profiles[name] = dict(logical_cpus=cpus, default_slots=slots,
                              fit_batches=fit(max(0, slots - len(running)), protect or name=="play"))
    profile = state.get("profile", "gaming")
    total = len(state["slots"]) if state else profiles["gaming"]["default_slots"]
    free = max(0, total - len(running))
    estimate = fit(free)
    # Recommend one batch at a time during play. Neither change the supervisor
    # nor presume that it will give a new submission priority over pending work.
    advise = min(estimate, max(0, 1 - len(running))) if protect else estimate
    if pending or state.get("draining"):
        advise = 0
    # Show the same floors used by d_queue.admit. The supervisor still decides.
    ram_floor, commit_floor = (1400, 8448) if protect else (1024, 1536)
    return dict(players=players, worker_budget=seats, batch_reserve_mib=cost,
                available_mib=available, commit_headroom_mib=headroom,
                next_batch_min_available_mib=ram_floor + reserved + cost,
                next_batch_min_commit_headroom_mib=commit_floor + reserved + cost,
                client_detected=retail, protect_play=protect, reserved_mib=reserved,
                service_live=bool(state), profile=profile, slots=total, running=len(running),
                pending=pending, draining=state.get("draining", False),
                fit_before_pending=estimate, suggested_new_batches=advise,
                suggested_new_seats=advise * players, default_profiles=profiles,
                scope="Snapshot only. Includes current reservations. Default profiles are hypothetical. "
                      "No CPU or frame rate guarantee.")


def plan(players, restart, playing):
    state = d_queue.live()
    pending = sum(1 for _ in d_queue.QUEUE.glob("*.pending"))
    allowed = psutil.Process().cpu_affinity()
    result = budget(players, restart, *d_queue.memory(), state, pending, len(allowed),
                    d_queue.retail_active(), playing)
    result["cpu_busy_percent_250ms"] = psutil.cpu_percent(interval=.25)
    result["pinned_client_cpu_overlap"] = sorted(
        set(state.get("cpus", [])) & d_queue.retail_pins(allowed))
    return result


def stats(numbers):
    values = list(numbers)
    if not values:
        return None
    return dict(count=len(values), min=round(min(values), 5), median=round(median(values), 5),
                max=round(max(values), 5))


def overlap(windows):
    # End before start on ties: two consecutive half-open intervals do not overlap.
    changes = [(t, delta) for start, end in windows for t, delta in ((start, 1), (end, -1))]
    high = active = 0
    for _, delta in sorted(changes):
        active += delta
        high = max(high, active)
    return high


def concurrency(rows):
    """Only compare monotonic clocks for jobs overlapping in wall time.

    This avoids counting runs from different boots together. Guest replacement
    counts only the final seats, never a temporary replay host or retired guest.
    """
    batches = overlap((r["started"], r["ended"]) for r in rows)
    seats = max(overlap(window for r in rows if r["started"] <= point < r["ended"]
                        for window in r["intervals_ns"])
                for point in {r["started"] for r in rows})
    return batches, seats


def cache_stats(events):
    """Compare medians only within a single content key and cache kind."""
    timings = defaultdict(lambda: defaultdict(list))
    counts = Counter()
    for event in events:
        status, seconds = event["status"], event["elapsed_s"]
        counts[status] += 1
        if event.get("key") and status in ("miss", "rebuilt", "hit"):
            timings[event["key"]]["hit" if status == "hit" else "build"].append(seconds)
    comparisons = []
    for groups in timings.values():
        if groups["hit"] and groups["build"]:
            build, hit = median(groups["build"]), median(groups["hit"])
            comparisons.append(dict(build_count=len(groups["build"]), hit_count=len(groups["hit"]),
                                    build_median_s=round(build, 5), hit_median_s=round(hit, 5),
                                    difference_s=round(build - hit, 5)))
    return dict(counts=dict(counts), elapsed_s=stats(e["elapsed_s"] for e in events),
                same_key_comparisons=comparisons)


def timing(job, result):
    start, end = result["started"], result["ended"]
    created = int(job.split("-")[0]) / 1e9
    submitted = result["request"].get("submitted")
    if not (0 < created <= start < end and math.isfinite(end)
            and (submitted is None or created <= submitted <= start)):
        raise ValueError("Invalid queue clocks")
    return dict(started=start, ended=end, elapsed_s=round(end - start, 5),
                freeze_and_wait_s=round(start - created, 5),
                queue_wait_s=None if submitted is None else round(start - submitted, 5))


def run_dir(queue, job):
    with (queue / (job + ".log")).open(encoding="utf8") as log:
        root = Path(log.readline(2048).strip())
    if (root.parent != queue.parent or not re.fullmatch(r"dlab-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}", root.name)
            or root.resolve(strict=True) != root):
        raise ValueError("Unexpected D run location")
    return root


def verified(queue, job, result):
    row = timing(job, result)
    req = result["request"]
    _, snapshot = d_freeze.read_snapshot(queue, req["frozen"], req["sha256"])
    root = run_dir(queue, job)
    report = d_report.verify(root)
    session = d_report.read(root, "session")
    n = report["players"]
    if not (report["status"] == "PASS" and 2 <= n <= 8 and not session["client"]
            and session["queue_sha256"] == req["sha256"] and snapshot["argv"] == req["original"]
            and snapshot["options"]["players"] == n and set(session["cpu_set"]) == set(result["cpus"])):
        raise ValueError("Batch and queue receipts disagree")
    intervals = []
    for i in range(n):
        folder = root / str(i)
        start = d_report.read(folder, "schedule")["started_ns"]
        end = d_report.read(folder, "process")["last_live_ns"]
        if not (type(start) is type(end) is int and 0 < start < end):
            raise ValueError("Invalid seat clocks")
        intervals.append((start, end))
    builds = d_report.read(root, "build-cache")["builds"]
    db = d_report.read(root, "project").get("db_cache")
    database = [dict(status=db["status"], key=db.get("key"),
                     elapsed_s=round(db["elapsed_ms"] / 1000, 5))] if db else []
    row.update(job=job, run=root.name, players=n, profile=result["profile"], cpus=result["cpus"],
               intervals_ns=intervals, turns=report["end"] - report["start"],
               private_before_release_mib=report["memory"]["total_private_mib"],
               build_s=round(sum(e["elapsed_s"] for e in builds), 5),
               build_wait_s=round(sum(e["wait_s"] for e in builds), 5),
               compile_s=round(sum(e["compile_s"] for e in builds), 5),
               build_status=[e["status"] for e in builds], db_status=db["status"] if db else None,
               db_s=database[0]["elapsed_s"] if database else None)
    return row, builds, database


def report(jobs, required=0):
    queue = d_queue.QUEUE
    if len(set(jobs)) != len(jobs) or not jobs:
        raise ValueError("Expected distinct queue job IDs")
    rows, errors, pending, builds, databases = [], {}, [], [], []
    seen = set()
    for job in jobs:
        d_freeze.job_id(job)
        try:
            path = queue / (job + ".result")
            if not path.exists():
                if path.with_suffix(".pending").exists() or path.with_suffix(".running").exists():
                    pending.append(job)
                    continue
            result = json.loads(path.read_bytes())
            if result["status"] != "passed" or result["exit_code"] != 0:
                errors[job] = "Queue did not pass"
                continue
            row, compiled, db = verified(queue, job, result)
            if row["run"] in seen:
                errors[job] = "Repeated D run"
                continue
            seen.add(row["run"])
            rows.append(row)
            builds.extend(compiled)
            databases.extend(db)
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            # Keep paths and raw game data out of the summary.
            errors[job] = "Receipt verification failed: " + type(exc).__name__
    parallel, seats = concurrency(rows) if rows else (0, 0)
    span = max(r["ended"] for r in rows) - min(r["started"] for r in rows) if rows else None
    status = "PASS" if seats >= required else "FAIL"
    if errors or pending:
        status = "FAIL" if errors else "PENDING"
    return dict(status=status, errors=errors, pending=pending, verified_batches=len(rows),
                parallel_jobs=parallel, concurrent_seats=seats, required_seats=required,
                overlap_met=seats >= required if required else None,
                execution_span_s=round(span, 5) if span else None,
                elapsed_s=stats(r["elapsed_s"] for r in rows),
                freeze_and_wait_s=stats(r["freeze_and_wait_s"] for r in rows),
                queue_wait_s=stats(r["queue_wait_s"] for r in rows if r["queue_wait_s"] is not None),
                per_batch_private_before_release_mib=stats(r["private_before_release_mib"] for r in rows),
                build_cache=cache_stats(builds), database_cache=cache_stats(databases),
                samples=[{k: v for k, v in r.items() if k != "intervals_ns"} for r in rows],
                scope="Verified final seats only. Batch memory samples are neither additive nor peaks. "
                      "Older jobs have only the combined freeze and wait time.")


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    preview = sub.add_parser("plan", help="Estimate current spare slots without starting a service")
    preview.add_argument("--players", type=int, choices=range(2, 9), default=2)
    preview.add_argument("--restart-guest", action="store_true")
    preview.add_argument("--playing", action="store_true", help="Reserve client headroom even before launch")
    read = sub.add_parser("report", help="Read selected queue job IDs, never the latest directory")
    read.add_argument("jobs", nargs="+")
    read.add_argument("--require-overlap", type=int, choices=range(65), default=0, metavar="SEATS")
    args = parser.parse_args(argv)
    try:
        if args.action == "plan":
            data = plan(args.players, args.restart_guest, args.playing)
        else:
            data = report(args.jobs, args.require_overlap)
        print(json.dumps(data, indent=2, allow_nan=False))
        return {"PASS": 0, "FAIL": 1, "PENDING": 3}[data.get("status", "PASS")]
    except (OSError, ValueError, psutil.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
