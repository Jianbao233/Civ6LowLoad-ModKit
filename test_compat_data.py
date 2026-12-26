"""Synthetic offline SQLite checks. No game installation or XP2 runtime required."""
import copy
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest

import compat_data as cd
import core_info
import d_realmap as rm


BASE = """
CREATE TABLE Terrains(TerrainType TEXT PRIMARY KEY, Water INTEGER);
CREATE TABLE Features(FeatureType TEXT PRIMARY KEY, Tiles INTEGER);
CREATE TABLE Resources(ResourceType TEXT PRIMARY KEY);
CREATE TABLE Technologies(TechnologyType TEXT PRIMARY KEY, Cost INTEGER);
INSERT INTO Terrains VALUES ('T_LAND',0),('T_SEA',1);
INSERT INTO Features VALUES ('F_LOW',1),('F_REMOVE',1),('F_TWIN',2);
DELETE FROM Features WHERE FeatureType='F_REMOVE';
INSERT INTO Resources VALUES ('R_C');
INSERT INTO Technologies VALUES ('TECH_SAMPLE',10);
"""


class FingerprintTest(unittest.TestCase):
    def setUp(self):
        stage = tempfile.TemporaryDirectory()
        self.addCleanup(stage.cleanup)
        self.base = Path(stage.name).resolve()
        self.db = self.base / "sample.sqlite"
        self.apply(BASE)
        self.report = cd.fingerprint(self.db)

    def apply(self, sql):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript(sql)
            conn.commit()

    def changes(self):
        return cd.compare(self.report, cd.fingerprint(self.db))

    def test_contiguous_gameinfo_index_after_delete(self):
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT rowid FROM Features WHERE Tiles>1").fetchone(), (3,))
            out = io.StringIO()
            core_info._emit(conn, out, "Features", False)
            self.assertLess(out.getvalue().index("F_LOW"), out.getvalue().index("F_TWIN"))
            self.assertNotIn("F_REMOVE", out.getvalue())
        self.assertEqual(cd.map_layout(self.db)["lengths"], {1: 2})
        self.apply("UPDATE Features SET rowid=2 WHERE FeatureType='F_TWIN'")
        self.assertFalse(self.changes()["changed"])

    def test_order_shift_only(self):
        self.apply("UPDATE Resources SET rowid=4 WHERE ResourceType='R_C';"
                   "UPDATE Terrains SET rowid=5 WHERE TerrainType='T_LAND'")
        diff = self.changes()
        self.assertEqual(diff["ordered_types"], ["Terrains"])
        self.assertEqual(diff["rules"], [])
        self.assertFalse(diff["map_compatible"])
        self.assertTrue(diff["map_types_changed"])

    def test_changed_multiplicity(self):
        self.apply("UPDATE Features SET Tiles=3 WHERE Tiles=2")
        diff = self.changes()
        self.assertEqual(diff["rules"], ["Features"])
        self.assertEqual(diff["ordered_types"], [])
        self.assertFalse(diff["map_compatible"])

    def test_rule_only(self):
        self.apply("UPDATE Technologies SET Cost=20")
        diff = self.changes()
        self.assertEqual(diff["rules"], ["Technologies"])
        self.assertEqual(diff["schema"], [])
        self.assertTrue(diff["map_compatible"])

    def test_unused_table_and_column(self):
        self.apply("CREATE TABLE Extra(Key TEXT); ALTER TABLE Technologies ADD COLUMN Note TEXT")
        diff = self.changes()
        self.assertEqual(diff["schema"], ["Extra", "Technologies"])
        self.assertEqual(diff["added"], ["Extra"])
        self.assertTrue(diff["map_compatible"])

    def test_outside_map_id_range(self):
        self.apply("INSERT INTO Resources SELECT 'R_' || value FROM "
                   "(WITH RECURSIVE seq(value) AS (SELECT 1 UNION ALL SELECT value+1 FROM seq WHERE value<52) SELECT * FROM seq)")
        self.report = cd.fingerprint(self.db)
        self.apply("INSERT INTO Resources VALUES ('R_APPEND')")
        self.assertTrue(self.changes()["map_compatible"])
        self.assertEqual(self.changes()["ordered_types"], ["Resources"])

    def test_no_row_contents(self):
        report = json.dumps(self.report)
        for name in ("F_TWIN", "T_LAND", "TECH_SAMPLE", str(self.base.name)):
            self.assertNotIn(name, report)
        self.assertFalse(cd.compare(self.report, json.loads(report))["changed"])

    def test_block_missing_columns_and_views(self):
        self.apply("ALTER TABLE Features RENAME COLUMN Tiles TO Other")
        self.assertEqual(self.changes()["schema"], ["Features"])
        self.assertFalse(self.changes()["map_compatible"])
        with self.assertRaises(ValueError):
            cd.map_layout(self.db)
        self.apply("ALTER TABLE Features RENAME TO Original; CREATE VIEW Features AS "
                   "SELECT FeatureType,Other AS Tiles FROM Original")
        with self.assertRaises(ValueError):
            cd.map_layout(self.db)

    def test_no_implied_order_after_schema_migration(self):
        self.apply("DROP TABLE Resources; CREATE TABLE Resources(ResourceType TEXT PRIMARY KEY) WITHOUT ROWID;"
                   "INSERT INTO Resources VALUES ('R_C')")
        delta = self.changes()
        self.assertFalse(delta["map_compatible"])
        self.assertIn("Resources", delta["ordered_types"])
        with self.assertRaisesRegex(ValueError, "row order"):
            cd.map_layout(self.db)

    def test_report_map_edit_rejected(self):
        edited = dict(self.report, map_types="5"*64)
        with self.assertRaisesRegex(ValueError, "damaged"):
            cd.compare(edited, self.report)

    def test_live_database_rejected(self):
        for suffix in ("-wal", "-journal", "-shm"):
            sidecar = Path(str(self.db)+suffix)
            sidecar.touch()
            with self.assertRaisesRegex(ValueError, "sidecar"):
                cd.fingerprint(self.db)
            sidecar.unlink()

    def test_cli_codes_and_immutable_baseline(self):
        report = self.base / "baseline.json"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(cd.main(["fingerprint", str(self.db), "--out", str(report)]), 0)
            raw = report.read_bytes()
            self.assertEqual(cd.main(["diff", str(report), str(self.db)]), 0)
            self.apply("UPDATE Features SET Tiles=4 WHERE Tiles=2")
            self.assertEqual(cd.main(["diff", str(report), str(self.db)]), 1)
            self.assertEqual(cd.main(["fingerprint", str(self.db), "--out", str(report)]), 2)
            self.assertEqual(report.read_bytes(), raw)
            report.write_text("{}", encoding="utf-8")
            self.assertEqual(cd.main(["diff", str(report), str(self.db)]), 2)

    def cli(self, *argv):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = cd.main(list(map(str, argv)))
        return code, json.loads(out.getvalue() or err.getvalue())

    def test_cli_complete_file_changes_outside_rule_columns(self):
        self.apply("CREATE TABLE Units(UnitType TEXT PRIMARY KEY, Maintenance INTEGER, Range INTEGER);"
                   "INSERT INTO Units VALUES ('U_A',1,2);"
                   "CREATE TABLE Extra(Value INTEGER); INSERT INTO Extra VALUES (90)")
        report = self.base / "source.json"
        status, summary = self.cli("fingerprint", self.db, "--out", report)
        self.assertEqual(status, 0)
        embedded = cd.fingerprint(self.db)
        self.assertNotIn("file_sha256", embedded)
        self.assertEqual(embedded["digest"], summary["digest"])
        self.assertEqual(summary["file_sha256"], hashlib.sha256(self.db.read_bytes()).hexdigest())
        for sql in ("UPDATE Units SET Maintenance=3", "UPDATE Units SET Maintenance=1, Range=7",
                    "UPDATE Units SET Range=2; UPDATE Extra SET Value=91"):
            self.apply(sql)
            status, result = self.cli("diff", report, self.db)
            self.assertEqual(status, 1)
            self.assertTrue(result["file_changed"])
            self.assertFalse(result["semantic_changed"])
            self.assertEqual(result["file_status"], "different")
            self.assertTrue(result["changed"])
            status, semantic = self.cli("diff", self.db, report, "--semantic-only")
            self.assertEqual(status, 0)
            self.assertEqual(semantic["file_status"], "skipped")
            self.assertIsNone(semantic["file_changed"])

    def test_cli_legacy_unknown_instead_of_equal(self):
        baseline = self.base / "earlier.json"
        baseline.write_text(json.dumps(self.report))
        for a, b in ((baseline, baseline), (self.db, baseline), (baseline, self.db)):
            status, result = self.cli("diff", a, b)
            self.assertEqual(status, 2)
            self.assertIsNone(result["file_changed"])
            self.assertIsNone(result["changed"])
            self.assertEqual(result["file_status"], "unknown")
        self.assertEqual(self.cli("diff", baseline, self.db, "--semantic-only")[0], 0)
        self.apply("UPDATE Technologies SET Cost=11")
        status, result = self.cli("diff", baseline, self.db)
        self.assertEqual(status, 1)
        self.assertTrue(result["semantic_changed"])
        self.assertIsNone(result["file_changed"])

    def test_cli_detects_inconsistent_file_hash(self):
        status, full = self.cli("fingerprint", self.db)
        self.assertEqual(status, 0)
        invalid = self.base / "invalid.json"
        invalid.write_text(json.dumps(dict(full, file_sha256="e"*64)))
        self.assertEqual(self.cli("diff", invalid, self.db)[0], 2)

    def test_corrupt_report(self):
        invalid = copy.deepcopy(self.report)
        invalid["tables"]["Features"]["rules"] = "e"*64
        with self.assertRaises(ValueError):
            cd.compare(invalid, self.report)

    def test_map_export_and_staging(self):
        layout = cd.map_layout(self.db)
        rows = [[0, -1, -1, 0] for _ in range(rm.N)]
        rows[0][1] = rows[1][1] = 1
        multi = rm._multi(rm._usage(rows), layout)
        self.assertEqual(multi, [0, 2] + [0]*38)
        data = dict(rm.HEADER, tiles=rows, multi=multi, map_types=layout["map_types"],
                    save_sha256="a"*64, sha256=hashlib.sha256(rm.encode(rows, multi)).hexdigest())
        data["binding"] = rm._binding(data)
        source = self.base / "grid.json"
        source.write_text(json.dumps(data))
        meta = rm.load(source, 2)
        self.assertEqual(rm.check_database(meta, self.db), self.report["map_types"])
        self.apply("CREATE TABLE Extra(Value INTEGER); UPDATE Technologies SET Cost=30")
        self.assertEqual(rm.check_database(meta, self.db), self.report["map_types"])
        with self.assertRaises(ValueError):
            rm.check_database(dict(meta, multi=[0]*40), self.db)
        self.apply("UPDATE Features SET rowid=4 WHERE FeatureType='F_LOW'")
        with self.assertRaisesRegex(ValueError, "Map type order"):
            rm.check_database(meta, self.db)
        source.write_text(json.dumps(dict(data, map_types="b"*64)))
        with self.assertRaisesRegex(ValueError, "binding"):
            rm.load(source, 2)
        source.write_text(json.dumps(dict(data, **rm.LEGACY)))
        with self.assertRaisesRegex(ValueError, "community.py map"):
            rm.load(source, 2)

    def test_check_unknown_map_ids(self):
        unknown = rm._usage([[2, 1, 2, 1]])
        with self.assertRaisesRegex(ValueError, "Unknown map ID"):
            rm._multi(unknown, cd.map_layout(self.db))
