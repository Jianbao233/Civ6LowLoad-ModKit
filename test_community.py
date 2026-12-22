"""Offline checks. Synthetic data only. No client or XP2 required."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import community
import core_commands
import core_fresh
import d_actions
import d_lab
import d_project
import d_realmap
import d_report
import d_session
import installation
import solo_world


class PreviewTests(unittest.TestCase):
    def test_first_build_in_empty_checkout(self):
        import d_cache
        with tempfile.TemporaryDirectory() as tmp,patch.dict(d_cache.os.environ,
                LLQA_BUILD_CACHE="1",CL="",_CL_="",LINK="",_LINK_="",LIB="",INCLUDE=""):
            root=Path(tmp).resolve()
            cache=root/"runs"/"d-build-cache"
            target=root/"test.bin"
            with patch.object(d_cache,"CACHE",cache):
                d_cache.build(target,lambda:"a"*64,lambda:target.write_bytes(b"sample"))
                self.assertTrue(cache.is_dir())
                target.unlink()
                d_cache.build(target,lambda:"a"*64,lambda:self.fail("expected a cache hit"))
                self.assertEqual(target.read_bytes(),b"sample")

    def test_manifest_files_stay_local(self):
        project=Path("examples/Smoke").resolve()
        self.assertEqual(d_project.relative_input(project,"check.lua"),project/"check.lua")
        for name in ("../check.lua","//server/dir/file.sql","C:/file.lua","file.lua:extra","a/../file","NUL.txt"):
            with self.subTest(name=name),self.assertRaises(ValueError):
                d_project.relative_input(project,name)

    def test_libraries(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            (p/"steamapps").mkdir()
            (p/"steamapps/libraryfolders.vdf").write_text('"path" "X:\\\\Steam Library"\n"path" "relative"\n')
            self.assertEqual(list(installation.libraries(p)),[p,Path("X:/Steam Library")])

    def test_local_install_only(self):
        for path in ("relative",r"\\server\games",str(community.HERE)):
            with patch.dict(installation.os.environ,CIV6_GAME=path), self.assertRaises(ValueError):
                installation.find_game()

    def test_unsafe_selection(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(community,"RUNS",Path(tmp)):
            (Path(tmp)/"solo.json").write_text('{"archive":"../outside"}')
            with self.assertRaises(ValueError):
                community.selection("solo")

    def test_installation_not_needed_for_manifest(self):
        plan=d_project.manifest(Path("examples/Smoke"))
        self.assertEqual([i["file"] for i in plan["actions"]],["check.sql","check.lua"])
        with self.assertRaises(ValueError):
            d_project.manifest(Path("examples/Smoke"),["unknown"])

    def test_bad_markup(self):
        with self.assertRaises(ValueError):
            d_project.read_xml(b"<!DOCTYPE bad><GameInfo/>")

    def test_sql_xml(self):
        with sqlite3.connect(":memory:") as db:
            d_project.apply(db,[("a.sql",b"CREATE TABLE T(k TEXT PRIMARY KEY, v INT)"),
                ("b.xml",b'<GameInfo><T><Row k="x" v="1"/><Update><Where k="x"/><Set v="3"/></Update></T></GameInfo>')])
            self.assertEqual(db.execute("select v from T").fetchone(),(3,))
            with self.assertRaises(sqlite3.DatabaseError):
                d_project.apply(db,[("escape.sql",b"ATTACH ':memory:' AS external")])

    def test_scenarios(self):
        for scenario in ("smoke","actions"):
            args=d_lab.parse(["run","--project","examples/Smoke","--scenario","scenarios/"+scenario+".json","--actions"])
            self.assertTrue(d_lab.scenario(args))
        solo_world.validate_options(dict(scenario=json.loads(Path("scenarios/solo.json").read_bytes()),cut=1,end=2))

    def test_handoff(self):
        args=d_lab.parse(["run","--project","examples/Smoke","--settle","--handoff"])
        names=[x["name"] for x in d_lab.scenario(args)]
        self.assertNotIn("end-0-1",names)
        self.assertIn("end-1-1",names)
        self.assertLess(names.index("seat-ai"),names.index("rejoin-link"))
        self.assertLess(names.index("seat-human"),names.index("rejoined-active"))

    def test_map(self):
        rows=[[0,-1,-1,0] for _ in range(d_realmap.N)]
        self.assertEqual(len(d_realmap.encode(rows,[0]*40)),4*d_realmap.N+72)
        rows[3][1]=44
        with self.assertRaises(ValueError):
            d_realmap.encode(rows,[0]*40)

    def test_seats(self):
        for n in range(2,9):
            self.assertEqual(len(list(d_session.settle(n))),n+1)
            with self.assertRaises(ValueError):
                d_session.request(dict(actor=n,code="return true"),0,n)

    def test_bad_commands(self):
        for step in [b'{"op":"end","op":"advance"}',b'{"op":"lua","code":"\\u001b"}']:
            with self.assertRaises(ValueError):
                core_commands.encode(step,1)
        with self.assertRaises(ValueError):
            d_actions.guard(dict(code="--wire 0"))

    def test_bad_header(self):
        with self.assertRaises(ValueError):
            core_fresh.header(b"NOTASAVE")

    def test_event_required(self):
        with self.assertRaises(ValueError):
            d_report.require_events({"delivered":{},"notifications":{}},["GameEvents.OnGameTurnStarted"])

    def test_no_fake_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            (p/"failure.json").write_text("{}")
            (p/"results.json").write_text('{"status":"PASS"}')
            with self.assertRaises(ValueError):
                d_report.verify(p)


if __name__=="__main__":
    unittest.main()
