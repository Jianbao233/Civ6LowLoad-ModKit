"""Synthetic coverage checks. No client, saved game, network or Lua execution."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import compat_coverage as coverage


def index(items):
    return {item["name"]: item for item in items}


def make_project(project, source, mod="example", extra=""):
    project.mkdir()
    (project / "example.modinfo").write_text(
        f'<Mod id="{mod}" version="2"><FrontEndActions>'
        '<AddGameplayScripts id="front"><File>front.lua</File></AddGameplayScripts>'
        '</FrontEndActions><InGameActions><AddUserInterfaces id="ui"><File>ui.lua</File></AddUserInterfaces>'
        '<AddGameplayScripts id="base"><Properties><LoadOrder>5</LoadOrder></Properties>'
        f'<File>main.lua</File></AddGameplayScripts>{extra}</InGameActions></Mod>', encoding="utf-8")
    (project / "main.lua").write_bytes(source.encode("utf-8"))


class StaticTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name) / "mod"

    def test_token_boundaries(self):
        make_project(self.project, r"""
-- Events.TurnBegin.Add(fake)
--[==[ Game.GetCurrentGameTurn() ]=]
Events.CityInitialized.Add(fake) ]==]
local s = "quote \" and Events.Combat.Add(fake)"
local t = [=[Events.TurnBegin.Add(fake)]=]
local u = 'Game:SetProperty("No",1)'
Events -- test
 . UnitMoved . Add (test)
GameEvents["OnGameTurnStarted"].Add(test)
Events[ [=[Combat]=] ]["Add"](test)
Events.UnitMoved.Remove(test)
Events.CityInitialized.Call()
Events.TurnBegin()
GameEvents.Bonus.TestAll()
Game:SetProperty("state", Game.GetCurrentGameTurn())
local id = GameInfo.Units["id"].Index
local people = Players[0]:GetCities()
""")
        p = coverage.inspect(self.project)
        events = index(p["events"])
        self.assertEqual(set(events), {"Events.UnitMoved", "GameEvents.OnGameTurnStarted", "Events.Combat"})
        self.assertEqual(events["Events.UnitMoved"]["sites"], [{"file": "main.lua", "line": 8}])
        self.assertEqual(events["Events.UnitMoved"]["bridge"], "queued")
        self.assertEqual(events["Events.UnitMoved"]["status"], "unknown")
        self.assertEqual(events["GameEvents.OnGameTurnStarted"]["bridge"], "synchronous")
        self.assertEqual(set(index(p["event_operations"])), {"Events.UnitMoved.Remove", "Events.TurnBegin.Call",
                         "Events.CityInitialized.Call", "GameEvents.Bonus.TestAll"})
        self.assertEqual(set(index(p["apis"])), {"Game:SetProperty", "Game.GetCurrentGameTurn",
                                                "GameInfo.Units", "?:GetCities"})
        self.assertFalse(p["uncertain"])

    def test_unsupported_and_synthetic(self):
        make_project(self.project, """
Events.GameCoreEventPublishComplete.Add(fn)
LuaEvents.Bonus.Add(fn)
Events.NotImplemented.Add(fn)
Events[dynamic].Add(fn)
local bus = GameEvents
bus.Bonus.Add(fn)
include("external")
Events["x" .. name].Add(fn)
""")
        p = coverage.inspect(self.project)
        self.assertEqual({e["status"] for e in p["events"]}, {"unbridged"})
        self.assertEqual(len(p["events"]), 3)
        self.assertEqual({d["line"] for d in p["uncertain"]}, {5, 6, 7, 8, 9})
        self.assertNotIn("external", json.dumps(p["apis"]))
        for sample in ("'incomplete", "--[==[not closed", "[[invalid"):
            with self.assertRaises(ValueError):
                coverage.tokenize(sample)

    def test_manifest_scope_and_multiple_projects(self):
        make_project(self.project, "Game.GetCurrentGameTurn()", extra=
                     '<AddGameplayScripts id="opt" criteria="A"><File>optional.lua</File></AddGameplayScripts>')
        other = self.project.parent / "other"
        make_project(other, "return true", mod="different")
        self.assertEqual(len(coverage.inspect(self.project)["files"]), 1)
        (self.project / "optional.lua").write_text("Events.TurnBegin.Add(test)", encoding="utf-8")
        p, q = coverage.coverage([self.project, other], criteria=["A"])["projects"]
        self.assertEqual([r["file"] for r in p["files"]], ["optional.lua", "main.lua"])
        self.assertEqual(p["events"][0]["name"], "Events.TurnBegin")
        self.assertFalse(q["events"])
        with self.assertRaises(ValueError):
            coverage.coverage([self.project, other], criteria=["Unknown"])

    def test_invalid_paths(self):
        for n, path in enumerate(("../test.lua", "C:/test.lua", "//host/a/b.lua", "x.lua:y", "a/../x.lua")):
            project = self.project.parent / str(n)
            make_project(project, "return true", extra=
                         f'<AddGameplayScripts id="bad"><File>{path}</File></AddGameplayScripts>')
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "relative action"):
                coverage.inspect(project)

    def test_api_reference_and_dynamic_key(self):
        make_project(self.project, "local turn = Game.GetCurrentGameTurn\nGame[method]()")
        p = coverage.inspect(self.project)
        self.assertEqual(p["apis"][0]["kind"], "reference")
        self.assertEqual(p["uncertain"][0]["status"], "unknown")

    def test_cli_does_not_claim_static_delivery_or_overwrite(self):
        make_project(self.project, "Events.UnitMoved.Add(fn)")
        output = self.project.parent / "report.json"
        argv = ["--project", str(self.project)]
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            self.assertEqual(coverage.main(argv), 0)
            self.assertNotIn(str(self.project).replace("\\", "\\\\"), out.getvalue())
            self.assertEqual(coverage.main(argv + ["--output", str(output), "--strict"]), 1)
            text = output.read_bytes()
            self.assertEqual(coverage.main(argv + ["--output", str(output)]), 2)
            self.assertEqual(text, output.read_bytes())
            self.assertEqual(coverage.main(argv + ["--require-event", "Events.TurnBegin"]), 1)
            self.assertEqual(coverage.main(argv + ["--require-event", "GameEvents._other"]), 2)


class ReceiptTests(unittest.TestCase):
    """Mock only D scenario evaluation. Keep the real seal, summary and input checks."""
    def setUp(self):
        import d_project
        import d_report

        self.report = d_report
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name) / "project"
        self.run = self.project.parent / "run"
        self.run.mkdir()
        make_project(self.project, "\ufeffEvents.TurnBegin.Add(check)\r\nGameEvents.Bonus.Add(check)\r\n"
                     "GameEvents.OnlyLua.Call()\r\n", extra=
                     '<AddGameplayScripts id="opt" criteria="A"><File>extra.lua</File></AddGameplayScripts>')
        (self.project / "extra.lua").write_bytes(b"return true")
        self.write("project", d_project.manifest(self.project))
        self.write("session", dict(mode="run", code=d_report.sources()))
        result = dict(status="PASS", players=2, start=1, end=3)
        self.write("results", result)
        self.start = patch.object(d_report, "evaluate", return_value=result)
        self.start.start()
        self.addCleanup(self.start.stop)
        host = d_report.core_play.source_hashes()
        self.staged = hashlib.sha256(b"Events.TurnBegin.Add(check)\nGameEvents.Bonus.Add(check)\n"
                                     b"GameEvents.OnlyLua.Call()\n").hexdigest()
        for seat in range(2):
            (self.run / str(seat)).mkdir()
            self.write(f"{seat}/inputs", dict(sources=host, extensions=dict(scripts=1, hashes={
                "runtime/host.lua": host["core_runtime.lua"], "runtime/input0.lua": self.staged})))
            self.write(f"{seat}/results", dict(gameplay=dict(delivered={"TurnBegin": seat+1},
                       notifications={"Bonus": 2}, unbridged_events=[], callbacks=10)))
        self.seal()

    def write(self, name, data):
        (self.run / (name + ".json")).write_text(json.dumps(data), encoding="utf-8")

    def seal(self):
        self.write("seal", self.report.seal(self.run))

    def combined(self, **kwargs):
        return coverage.coverage([self.project], runs=[self.run], **kwargs)

    def test_strict_requires_attributed_project(self):
        with self.assertRaisesRegex(ValueError, "--project"):
            coverage.coverage(runs=[self.run], strict=True)
        with self.assertRaisesRegex(ValueError, "--project"):
            coverage.coverage(runs=[self.run], required=["Events.TurnBegin"], strict=True)

    def test_verified_native_counts_and_normalized_script(self):
        report = self.combined(strict=True, required=["Events.TurnBegin"])
        self.assertFalse(report["failures"])
        events = index(report["projects"][0]["events"])
        self.assertEqual(events["Events.TurnBegin"]["counts"], [1, 2])
        self.assertEqual(events["GameEvents.Bonus"]["status"], "native_triggered")
        self.assertNotIn("GameEvents.OnlyLua", events)
        self.assertTrue(self.combined(required=["GameEvents.OnlyLua"])["failures"])

    def test_partial_delivery_is_a_gap(self):
        self.write("1/results", dict(gameplay=dict(delivered={}, notifications={"Bonus": 1},
                   unbridged_events=["NoBridge"], callbacks=100)))
        self.seal()
        report = self.combined(strict=True)
        row = index(report["projects"][0]["events"])["Events.TurnBegin"]
        self.assertEqual(row["counts"], [1, 0])
        self.assertEqual(row["missing_seats"], [1])
        self.assertEqual(row["status"], "bridged_not_triggered")
        self.assertEqual(index(report["runs"][0]["events"])["Events.NoBridge"]["unbridged_seats"], [1])
        self.assertTrue(report["failures"])

    def test_run_only_combined_scenario(self):
        self.write("session", dict(mode="special", joint=True, code=self.report.sources()))
        self.seal()
        report = coverage.coverage(runs=[self.run])
        self.assertFalse(report["projects"])
        self.assertEqual(report["runs"][0]["scope"], "run-only")
        self.assertTrue(report["runs"][0]["joint"])
        with self.assertRaisesRegex(ValueError, "alone"):
            self.combined()

    def test_runner_warning_and_preserve_seal(self):
        self.write("session", dict(mode="run", code={}))
        self.seal()
        entry = self.combined()["runs"][0]
        self.assertFalse(entry["runner_current"])
        self.assertIn("warning", entry)
        out = self.run / "new.json"
        with redirect_stderr(io.StringIO()):
            self.assertEqual(coverage.main(["--run", str(self.run), "--output", str(out)]), 2)
        self.assertFalse(out.exists())

    def test_project_identity_criteria_and_history(self):
        other = self.project.parent / "other"
        make_project(other, "return true", mod="other")
        with self.assertRaisesRegex(ValueError, "manifest"):
            coverage.coverage([other], runs=[self.run])
        with self.assertRaisesRegex(ValueError, "criteria"):
            self.combined(criteria=["A"])
        (self.project / "main.lua").write_bytes(b"return true")
        with self.assertRaisesRegex(ValueError, "digests"):
            self.combined()

    def test_seal_and_each_worker_input(self):
        inputs = self.report.read(self.run / "1", "inputs")
        inputs["extensions"]["hashes"]["runtime/input0.lua"] = "b" * 64
        self.write("1/inputs", inputs)
        with self.assertRaisesRegex(ValueError, "receipts"):
            self.combined()
        self.seal()
        with self.assertRaisesRegex(ValueError, "Lua inputs"):
            self.combined()
        inputs["extensions"]["hashes"]["runtime/input0.lua"] = self.staged
        inputs["sources"]["core_events.inl"] = "a" * 64
        self.write("1/inputs", inputs)
        self.seal()
        with self.assertRaisesRegex(ValueError, "Host"):
            self.combined()


if __name__ == "__main__":
    unittest.main()
