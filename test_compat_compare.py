"""Synthetic D receipts, replayed through the real verifier without launching workers."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

import compat_compare as cc
import compat_runtime
import d_report


def put(root, key, value):
    (root / (key + ".json")).write_text(json.dumps(value), encoding="utf-8")


def seal(root):
    put(root, "results", d_report.evaluate(root))
    put(root, "seal", d_report.seal(root))


def fixture(root, number, *, score=1, notifications=1, owner="1", window=1, detail=True,
            stamped=False, custom=None, watched=None):
    root.mkdir()
    fp = cc.digest
    hashes = {key: fp(key) for key in (*cc.GAME, *cc.DATABASES, "core_lab.exe")}
    source = {key: hashes[key] for key in cc.DATABASES}
    source["sensitive.Civ6Save"] = fp("save")
    project = dict(mod="sensitive", version="1.0", manifest=fp("manifest"), actions=[], source=source,
                   gameplay_db=hashes["DebugGameplay.sqlite"], snapshot_only=True)
    code = {k: fp(k) for k in ("d_lab.py", "d_session.py", "d_report.py")}
    code["lab_state.lua"] = fp("runtime/input0.lua")
    session = dict(players=3, mode="run", turns=1, code=code, state_detail=detail, client=False,
                   case=None, queue_sha256=fp(number), cpus=2, required=["Events.TurnBegin"])
    put(root, "concurrent", dict(workers=3, workers_private_mib=120, controller_private_mib=number,
                                 total_private_mib=120 + number))
    plan = [dict(name="seat", code="return Game.GetLocalPlayer()"), dict(name="world", code="return LabState()"),
            dict(name="turn-0", advance=True), dict(name="world", code="return LabState()")]
    world = "\n".join(f"player.{s}.human=true" for s in range(3))
    if detail:
        world += "\ndetail.version=1\ndetail.plots=1\nplayer.0.research=0"
        world += "".join("\nplayer.0." + k + "=0" for k in ("faith", "religion", "pantheon", "science", "culture"))
        world += "\nplot.0=11111111111"
    final = world.replace("plot.0=11", "plot.0=1" + owner)
    if watched is not None:
        final += "\nproperty.sensitiveAccount=" + watched
    obs = [dict(seq=0, name="ready", turn=1, values=[r"Z:\sensitive\sample"] * 3),
           dict(seq=1, name="seat", turn=1, values=["0", "1", "2"]),
           dict(seq=2, name="world", turn=1, values=["turn=1\n" + world] * 3),
           dict(seq=3, name="turn-0", turn=2, values=["true"] * 3),
           dict(seq=4, name="world", turn=2, values=[f"turn=2\n{final}\nplayer.0.score={score}"] * 3)]
    if custom is not None:
        plan.append(dict(name="user-sensitiveScript", code="return sensitivePrivateLookup()"))
        obs.append(dict(seq=5, name=plan[-1]["name"], turn=2, values=[custom] * 3))
    put(root, "plan", plan)
    put(root, "observations", obs)
    save = dict(turn=1, width=2, height=2, sha256=fp("save"))
    staged = {k: fp(k) for k in (cc.CONGRESS, "map-header.bin", "runtime/host.lua",
                                 "runtime/options.txt", "runtime/info.lua", "runtime/input0.lua")}
    ext = dict(live=True, live_seats=3, interactive=True, fresh=True, hks=True, congress=True,
               take_seats=True, scripts=0, probes=1, hashes=staged)
    sources = {k: fp(k) for k in ("core_lab.cpp", "core_play.py")}
    sources["core_runtime.lua"] = fp("runtime/host.lua")
    if stamped:
        name = compat_runtime.REFERENCE
        pins = compat_runtime.PROFILES[name]
        for key, (path, _, _) in compat_runtime.FILES.items():
            if key == "congress":
                staged[cc.CONGRESS] = pins[key]
            else:
                hashes[Path(path).name] = pins[key]
        session["compatibility"] = dict(profile=name, fingerprint=fp({k: ("present", v) for k, v in pins.items()}))
        project["db"] = {k: fp(k) for k in ("digest", "schema", "ordered_types", "rules", "map_types")}
        sources["compat_receipt.py"] = fp("compat_receipt.py")
    put(root, "project", project)
    put(root, "session", session)
    for seat in range(3):
        worker = root / str(seat)
        worker.mkdir()
        pid = 100 * number + seat
        put(worker, "inputs", dict(hashes=hashes, counts={}, sources=sources, turns=2, save=save, extensions=ext))
        put(worker, "schedule", dict(cpus=[0, 1], priority=16384, pid=pid))
        metrics = dict(private_mib=40, working_mib=50, active=3, human=3)
        rows = [
            dict(phase="created", guid=d_report.core_play.lab.GUID, version="1.0.0", initialized=False),
            dict(phase="lua", sum=45, game=False, map=False),
            dict(phase="db", initialized=True, db_errors=0),
            dict(phase="fresh", turn=1, width=2, height=2, stream_bytes=0, consumed=0, **metrics),
            dict(phase="wire_open", side=seat, pid=pid),
        ]
        for entry in obs:
            if entry["seq"] == 3:
                rows.append(dict(phase="turn", turn=2, **metrics))
            rows.append(dict(phase="command", ok=True, sequence=entry["seq"], turn=entry["turn"],
                             value=entry["values"][seat]))
        rows.extend([
            dict(phase="wire_closed", count=0),
            dict(phase="gameplay", scripts=0, probes=1, delivered={"TurnBegin": 1}, queued_events=1,
                 filters=0, published=1, callbacks=1, unbridged="", native_events=notifications,
                 notifications={"Observed": notifications}),
            dict(phase="ready"), dict(phase="closed", initialized=False, releases=1, cleanups=10),
        ])
        (worker / "worker.log").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        if detail:
            (worker / "native.log").write_text(
                f"[D-CONTEXT] 1 \n[D-CONTEXT] 2 Events.TurnBegin={window}\n", encoding="utf-8")
        proc = dict(job_peak_private_mib=50, elapsed_s=number + seat, exit_code=0)
        put(worker, "process", proc)
        result = d_report.core_play.verify(rows, {}, save, 2, extensions=ext, ended=True)
        result.update(fresh=True, save_restored=False, exit_code=0, copies_verified=True,
                      memory=dict(proc, pid=pid, graphics_or_client_modules=[]))
        put(worker, "results", result)
    seal(root)


class Comparison(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.old = Path(directory.name) / "old"
        self.new = self.old.parent / "sensitive"
        fixture(self.old, 1)

    def cli(self, expected, *args):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            actual = cc.main([str(arg) for arg in args])
        data = stdout.getvalue()
        self.assertEqual(actual, expected, data[:400])
        self.assertNotIn("sensitive", data)
        return json.loads(data) if data else None

    def change_workers(self, mutate):
        for index in range(3):
            worker = self.new / str(index)
            data = d_report.read(worker, "inputs")
            mutate(data)
            put(worker, "inputs", data)
        seal(self.new)

    def test_export_verified_and_read_only(self):
        before = d_report.seal(self.old)
        out = self.old.parent / "receipt.json"
        self.cli(0, "export", self.old, "--output", out)
        self.assertNotIn("sensitive", out.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(out.read_bytes())["run"]["observations"]["checks"], 2)
        self.cli(2, "export", self.old, "--output", out)
        self.cli(2, "export", self.old, "--output", self.old / "note.json")
        self.cli(2, "compare", self.old, out)
        self.assertEqual(before, d_report.seal(self.old))

    def test_match_and_duplicate(self):
        fixture(self.new, 2)
        result = self.cli(0, "compare", self.old, self.new)
        self.assertEqual(result["status"], "MATCH")
        self.assertEqual(result["performance_delta_new_minus_old"], dict(total_private_mib=1, max_elapsed_s=1))
        self.assertIn("duplicate_worker_evidence", self.cli(2, "compare", self.old, self.old)["blocked"])

    def test_first_world_difference(self):
        fixture(self.new, 2, score=4)
        result = self.cli(1, "compare", self.old, self.new)
        self.assertEqual(result["first_difference"], dict(sequence=4, step="world", turn=2,
                         previous_world=2, seat=0, field="player.0.score", old="1", new="4"))
        self.assertIsNone(result["performance_delta_new_minus_old"])

    def test_plot_block_is_expanded(self):
        fixture(self.new, 2, owner="2")
        first = self.cli(1, "compare", self.old, self.new)["first_difference"]
        self.assertEqual((first["field"], first["old"], first["new"]), ("plot.0.owner", 0, 1))

    def test_event_only_change(self):
        fixture(self.new, 2, notifications=2)
        result = self.cli(1, "compare", self.old, self.new)
        self.assertIsNone(result["first_difference"])
        self.assertIn(dict(field="2.GameEvents.Observed", old=1, new=2), result["event_differences"])

    def test_window_only_change(self):
        fixture(self.new, 2, window=2)
        result = self.cli(1, "compare", self.old, self.new)
        self.assertEqual(result["event_differences"], [])
        self.assertEqual(result["first_event_window_difference"]["sequence"], 4)
        (self.new / "0/native.log").write_text("", encoding="utf-8")
        seal(self.new)
        self.assertEqual(self.cli(2, "export", self.new)["reason"], "missing_event_windows")

    def test_cross_build_cannot_bypass_tool_identity(self):
        fixture(self.new, 2)
        self.change_workers(lambda d: d["hashes"].update({cc.GAME[0]: cc.digest("other")}))
        self.cli(2, "compare", self.old, self.new)
        result = self.cli(3, "compare", self.old, self.new, "--cross-build")
        self.assertEqual(result["status"], "CROSS_BUILD_MATCH")
        self.change_workers(lambda d: d["sources"].update({"core_play.py": cc.digest("other")}))
        self.assertIn("tools.sources", self.cli(2, "compare", self.old, self.new, "--cross-build")["blocked"])

    def test_incomplete_build(self):
        fixture(self.new, 2)
        self.change_workers(lambda d: d["hashes"].pop(cc.GAME[0]))
        self.assertEqual(self.cli(2, "export", self.new)["reason"], "incomplete_or_unknown_runtime")

    def test_staged_host_and_source_must_agree(self):
        fixture(self.new, 2)
        self.change_workers(lambda d: d["extensions"]["hashes"].update({"runtime/host.lua": cc.digest("other")}))
        self.assertEqual(self.cli(2, "export", self.new)["reason"], "conflicting_staged_tool_sources")

    def test_affinity_drift_keeps_samples_separate(self):
        fixture(self.new, 2)
        for i in range(3):
            worker = self.new / str(i)
            put(worker, "schedule", dict(d_report.read(worker, "schedule"), cpus=[2, 3]))
        seal(self.new)
        result = self.cli(0, "compare", self.old, self.new)
        self.assertFalse(result["same_cpu_affinity"])
        self.assertIsNone(result["performance_delta_new_minus_old"])

    def test_probe_change_even_if_host_matches(self):
        fixture(self.new, 2)
        self.change_workers(lambda d: d["extensions"]["hashes"].update({"runtime/input0.lua": cc.digest("other")}))
        self.assertIn("tools.staged_by_seat", self.cli(2, "compare", self.old, self.new)["blocked"])

    def test_declared_profile_cannot_hide_runtime_drift(self):
        old = self.old.parent / "stamped"
        fixture(old, 1, stamped=True)
        fixture(self.new, 2, stamped=True)
        self.assertEqual(self.cli(0, "compare", old, self.new)["status"], "MATCH")
        # Recompute the file seal to exercise the real runtime check, not only tamper detection.
        for index in range(3):
            worker = self.new / str(index)
            data = d_report.read(worker, "inputs")
            data["hashes"][cc.GAME[0]] = cc.digest("other")
            put(worker, "inputs", data)
        put(self.new, "seal", d_report.seal(self.new))
        with self.assertRaisesRegex(ValueError, "Runtime receipt differs"):
            d_report.verify(self.new)
        result = self.cli(2, "compare", old, self.new, "--cross-build")
        self.assertEqual((result["status"], result["phase"]), ("REFUSED", "new"))

    def test_custom_step_and_numeric_reply_are_private(self):
        old = self.old.parent / "custom"
        fixture(old, 1, custom="12345678901234567")
        fixture(self.new, 2, custom="98765432109876543")
        result = self.cli(1, "compare", old, self.new)
        first = result["first_difference"]
        self.assertTrue(first["step"].startswith("custom-"))
        self.assertEqual(first["old"], {"sha256": cc.digest("12345678901234567")})
        self.assertEqual(first["new"], {"sha256": cc.digest("98765432109876543")})
        self.assertNotIn("12345678901234567", json.dumps(result))
        self.assertNotIn("98765432109876543", json.dumps(result))

    def test_watched_property_name_and_text_are_private(self):
        old = self.old.parent / "watched"
        fixture(old, 1, watched="string:sensitiveOld")
        fixture(self.new, 2, watched="string:sensitiveNew")
        first = self.cli(1, "compare", old, self.new)["first_difference"]
        self.assertEqual(first["step"], "world")
        self.assertTrue(first["field"].startswith("custom-"))
        self.assertNotEqual(first["old"]["sha256"], first["new"]["sha256"])

    def test_builtin_field_keeps_its_name_but_redacts_long_numbers(self):
        fixture(self.new, 2, score=12345678901234567)
        first = self.cli(1, "compare", self.old, self.new)["first_difference"]
        self.assertEqual((first["field"], first["old"]), ("player.0.score", "1"))
        self.assertEqual(first["new"], {"sha256": cc.digest("12345678901234567")})

    def test_no_detail_means_unobserved_event_windows(self):
        fixture(self.new, 2, detail=False)
        self.assertIsNone(self.cli(0, "export", self.new)["run"]["event_windows_sha256"])
        self.assertIn("scenario.state_detail", self.cli(2, "compare", self.old, self.new)["blocked"])

    def test_source_database_drift_even_if_staged_database_matches(self):
        fixture(self.new, 2)
        project = d_report.read(self.new, "project")
        project["source"]["DebugGameplay.sqlite"] = cc.digest("other")
        put(self.new, "project", project)
        seal(self.new)
        result = self.cli(2, "compare", self.old, self.new, "--cross-build")
        self.assertEqual(result["blocked"], ["archive.DebugGameplay.sqlite"])

    def test_matching_output_does_not_override_plan_drift(self):
        fixture(self.new, 2)
        plan = d_report.read(self.new, "plan")
        plan[1]["code"] = "return OtherState()"
        put(self.new, "plan", plan)
        seal(self.new)
        self.assertIn("scenario.plan", self.cli(2, "compare", self.old, self.new)["blocked"])

    def test_seal_and_summary_are_both_required(self):
        put(self.old, "results", dict(status="PASS"))
        self.cli(2, "export", self.old)
        put(self.old, "seal", d_report.seal(self.old))
        self.cli(2, "export", self.old)

    def test_only_transport_port_is_normalized(self):
        def step(name, port):
            return cc.plan_digest([dict(name=name, code=f"--lab-rejoin: {port}")])
        self.assertEqual(step("rejoin-link", 11), step("rejoin-link", 12))
        self.assertNotEqual(step("user-case", 11), step("user-case", 12))
        with self.assertRaises(cc.Refused):
            step("rejoin-link", "11\nreturn true")


if __name__ == "__main__":
    unittest.main()
