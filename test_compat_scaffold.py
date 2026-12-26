"""Synthetic inputs only. No installation, dependencies or game processes required."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import compat_scaffold as wizard


class ScaffoldTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "user's mod 测试"
        self.project.mkdir()
        (self.root / "community.py").touch()
        self.start_patch = patch.object(wizard, "HERE", self.root)
        self.start_patch.start()
        self.addCleanup(self.start_patch.stop)
        self.manifest = self.project / "my.modinfo"
        self.manifest.write_text("""<Mod id="demo" version="2">
          <FrontEndActions><AddGameplayScripts id="fe"><File>front.lua</File></AddGameplayScripts></FrontEndActions>
          <InGameActions>
            <AddUserInterfaces id="ui"><File>hidden.xml</File></AddUserInterfaces>
            <AddGameplayScripts id="conditional" criteria="special"><File>extra.lua</File></AddGameplayScripts>
            <UpdateDatabase id="table"><File>demo.sql</File></UpdateDatabase>
            <AddGameplayScripts id="main"><File>main.lua</File></AddGameplayScripts>
          </InGameActions>
        </Mod>""", encoding="utf-8")
        for file in ("front.lua", "extra.lua", "hidden.xml"):
            (self.project / file).write_text("Game:SetProperty('Hidden',1)")
        (self.project / "demo.sql").write_text("CREATE TABLE Demo (Value INTEGER);")
        (self.project / "main.lua").write_text("""-- Game:SetProperty('Comment',1)
local decoy="Game:SetProperty('String',1)"
Game:SetProperty('Part' .. n, 7)
player.Game:SetProperty('NotGlobal',1)
GameEvents.OnGameTurnStarted.Add(function()
    Game:SetProperty('Turn',Game.GetCurrentGameTurn())
end)
Events.UnitMoved.Add(track)
""")

    def generate(self, *args):
        result = wizard.scaffold(self.project, *args)
        self.assertEqual(result["status"], "DRAFT")
        self.assertFalse(result["project_tested"])
        return (json.loads((self.root / result["plan"]).read_bytes()),
                json.loads((self.root / result["scenario"]).read_bytes()))

    def test_active_entries_and_candidates(self):
        plan, steps = self.generate()
        self.assertEqual([p["key"] for p in plan["watches"]], ["Turn"])
        candidate = plan["watches"][0]["candidate"]
        self.assertEqual(candidate["code"], "return Game:GetProperty('Turn')==Game.GetCurrentGameTurn()")
        self.assertNotIn(candidate, steps)
        self.assertIn("return GameInfo['Demo']~=nil", [s["code"] for s in steps])
        self.assertEqual(len({s["name"] for s in steps}), len(steps))
        self.assertTrue(all(isinstance(s["expected"], str) for s in steps))
        self.assertEqual(plan["archive"]["status"], "missing_or_invalid")
        self.assertIn("prepare --auto", plan["archive"]["next"])
        run = plan["commands"]["run"]
        self.assertIn(self.project.name, run)
        self.assertIn("GameEvents.OnGameTurnStarted", run)
        self.assertNotIn("Events.UnitMoved", run)
        self.assertNotIn("--settle", run)
        self.assertNotIn("--archive", run)
        self.assertTrue(plan["untested"])

    def test_conditions_and_unknown_criterion(self):
        plan, _ = self.generate(["special"])
        self.assertIn("Hidden", [p["key"] for p in plan["watches"]])
        for mode in ("run", "inspect"):
            self.assertIn("--criterion=special", plan["commands"][mode])
        with self.assertRaises(ValueError):
            self.generate(["other"])

    def test_new_output_only(self):
        def snapshot():
            return {p.name: p.read_bytes() for p in self.project.iterdir()}
        before = snapshot()
        first = wizard.scaffold(self.project)
        scenario = self.root / first["scenario"]
        scenario.write_text("my edits")
        again = wizard.scaffold(self.project)
        self.assertNotEqual(first["plan"], again["plan"])
        self.assertEqual(scenario.read_text(), "my edits")
        self.assertEqual(snapshot(), before)
        self.assertTrue(scenario.is_relative_to(self.root / "runs"))
        with self.assertRaises(ValueError):
            wizard.scaffold(self.root)

    def test_cli_failure_no_output(self):
        self.manifest.write_text('<Mod id="x"><InGameActions><AddGameplayScripts id="bad">'
                                 '<File>../outside.lua</File></AddGameplayScripts></InGameActions></Mod>')
        (self.root / "outside.lua").write_text("return true")
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(wizard.main(["--project", str(self.project)]), 1)
        self.assertEqual(json.loads(out.getvalue())["status"], "ERROR")
        self.assertFalse((self.root / "runs").exists())

    def test_cli_emits_draft_only(self):
        with patch("subprocess.Popen", side_effect=AssertionError("Unexpected process")), redirect_stdout(StringIO()) as out:
            self.assertEqual(wizard.main(["--project", str(self.project)]), 0)
        result = json.loads(out.getvalue())
        plan = json.loads((self.root / result["plan"]).read_bytes())
        self.assertEqual(result["archive"]["reason"], "no_duel_selection")
        self.assertEqual([cmd[2] for cmd in plan["commands"]["first_run"]],
                         ["doctor", "saves", "prepare", "smoke"])
        self.assertTrue((self.root / result["guide"]).is_file())
        self.assertFalse(result["project_tested"])

    def test_redirected_runs_rejected(self):
        target = self.root / "runs"
        real_lstat = Path.lstat
        def simulate_reparse(path):
            if path == target:
                return type("Reparse", (), {"st_file_attributes": 1024})()
            return real_lstat(path)
        target.mkdir()
        with patch.object(Path, "lstat", simulate_reparse), self.assertRaises(ValueError):
            self.generate()
        self.assertEqual(list(target.iterdir()), [])

    def test_archive_metadata_is_not_a_verdict(self):
        folder = self.root / "runs/save-demo"
        folder.mkdir(parents=True)
        selection = folder.parent / "duel.json"
        selection.write_text(json.dumps({"archive": folder.name}))
        files = [{"name": name} for name in (*wizard.DBS, "Duel.Civ6Save")]
        (folder / "archive.json").write_text(json.dumps(dict(schema="xp2-duel-v1", turn=1, files=files)))
        for row in files:
            (folder / row["name"]).touch()
        plan, _ = self.generate([], folder)
        self.assertEqual(plan["archive"]["status"], "present_unverified")
        self.assertIn("--archive", plan["commands"]["run"])
        auto = self.generate()[0]
        self.assertEqual(auto["archive"]["status"], "present_unverified")
        self.assertNotIn("--archive", auto["commands"]["run"])
        selection.write_text(json.dumps({"archive": "../elsewhere"}))
        self.assertEqual(self.generate()[0]["archive"]["status"], "missing_or_invalid")
        (folder / wizard.DBS[0]).unlink()
        with self.assertRaisesRegex(ValueError, "DebugConfiguration"):
            self.generate([], folder)

    def test_database_only_and_alternate_runner(self):
        (self.root / "community.py").unlink()
        self.manifest.write_text('<Mod id="data"><InGameActions><UpdateDatabase id="xml">'
                                 '<File>data.xml</File></UpdateDatabase></InGameActions></Mod>')
        data = self.project / "data.xml"
        data.write_text('<GameInfo><Foo><Row Value="x"/></Foo></GameInfo>')
        plan, steps = self.generate()
        self.assertEqual(plan["commands"]["run"][1], "d_lab.py")
        self.assertEqual(plan["watches"], [])
        self.assertIn("return GameInfo['Foo']~=nil", [s["code"] for s in steps])
        data.write_text("<!DOCTYPE bad><GameInfo/>")
        with self.assertRaises(ValueError):
            self.generate()


if __name__ == "__main__":
    unittest.main()
