import ast
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import compat_runtime as rt
else:
    import compat_runtime as rt


def _pin(filename, key):
    tree = ast.parse((rt.HERE / filename).read_text(encoding="utf-8-sig"))
    return next(node.value for node in tree.body if isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == key for t in node.targets))


class RuntimeTests(unittest.TestCase):
    def test_host_pins_agree_without_importing_workers(self):
        dlls = _pin("core_lab.py", "PINNED")
        pins = {"GameCore_XP2_FinalRelease.dll" if isinstance(k, ast.Name) and k.id == "XP2"
                else ast.literal_eval(k.right): ast.literal_eval(v) for k, v in zip(dlls.keys, dlls.values)}
        pins["icudt56l.dat"] = ast.literal_eval(_pin("core_play.py", "ICU_SHA"))
        pins["WorldCongress.lua"] = ast.literal_eval(_pin("core_payload.py", "CONGRESS_SHA"))
        expected = {Path(path).name: rt.PROFILES[rt.REFERENCE][k] for k, (path, _, _) in rt.FILES.items()}
        self.assertEqual(len(pins), 6)
        self.assertEqual(pins, expected)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths = {k: self.root / path for k, (path, _, _) in rt.FILES.items()}
        for k, path in self.paths.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(k.encode())
        self.pins = {k: hashlib.sha256(k.encode()).hexdigest() for k in self.paths}
        self.enterContext(patch.dict(rt._registry))
        self.enterContext(patch.object(rt, "_game_root", return_value=self.root))
        rt.register_profile("synthetic", self.pins)

    def test_six_changes_fail_closed(self):
        for key, path in self.paths.items():
            with self.subTest(key=key):
                def changed(k):
                    return "present", ("0" * 64 if k == key else rt.PROFILES[rt.REFERENCE][k])
                values = {row[0]: changed(k) for k, row in rt.FILES.items()}
                with patch.object(rt, "_read", side_effect=lambda root, rel: values[rel]):
                    with self.assertRaises(rt.RuntimeCompatibilityError) as exc:
                        rt.require_runtime()
                    report = exc.exception.report
                self.assertEqual(report["status"], "drift")
                self.assertIsNone(report["profile"])
                self.assertEqual(len(report["files"]), 6)
                self.assertEqual([r["id"] for r in report["files"] if r["status"] != "match"], [key])
                self.assertFalse(report["capabilities"]["xp2_runtime"])
                self.assertTrue(report["capabilities"]["static_inspection"])

    def test_approved_tuple_and_deterministic_cli(self):
        values = {row[0]: ("present", rt.PROFILES[rt.REFERENCE][k]) for k, row in rt.FILES.items()}
        with patch.object(rt, "_read", side_effect=lambda root, rel: values[rel]):
            report = rt.require_runtime()
            self.assertEqual(report["profile"], rt.REFERENCE)
            self.assertEqual(report["status"], "supported")
            self.assertTrue(report["ok"])
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(rt.main(["--json"]), 0)
            self.assertEqual(report, json.loads(out.getvalue()))

    def test_known_candidate_is_not_runnable(self):
        before = rt.runtime_report()
        self.assertEqual(before["profile"], "synthetic")
        self.assertEqual(before["status"], "unapproved")
        self.assertNotIn(self.root.name, json.dumps(before))
        self.pins.clear()
        with self.assertRaises(rt.RuntimeCompatibilityError):
            rt.require_runtime()
        rt._registry.pop("synthetic")
        after = rt.runtime_report()
        self.assertEqual(after["status"], "unknown")
        self.assertEqual(before["fingerprint"], after["fingerprint"])

    def test_mixed_known_files_are_rejected(self):
        other = {k: hashlib.sha256((k + "-other").encode()).hexdigest() for k in self.paths}
        rt.register_profile("another", other)
        self.paths["xp2"].write_bytes(b"xp2-other")
        report = rt.runtime_report()
        self.assertIsNone(report["profile"])
        self.assertEqual(report["status"], "mixed")
        self.assertEqual(report["reference_profile"], "synthetic")
        self.assertEqual([r["id"] for r in report["files"] if r["status"] == "other_profile"], ["xp2"])
        with self.assertRaises(rt.RuntimeCompatibilityError):
            rt.require_runtime()

    def test_missing_and_directory_retain_all_diagnostics(self):
        self.paths["xp2"].unlink()
        self.paths["icu"].unlink()
        self.paths["icu"].mkdir()
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(rt.main(["--json"]), 1)
        rows = {r["id"]: r["status"] for r in json.loads(out.getvalue())["files"]}
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows["xp2"], "missing")
        self.assertEqual(rows["icu"], "unreadable")
        self.assertNotIn(self.root.name, out.getvalue())

    def test_malformed_installation_does_not_leak(self):
        with patch.object(rt, "_game_root", side_effect=ValueError(str(self.root))):
            with self.assertRaises(rt.RuntimeCompatibilityError) as exc:
                rt.require_runtime()
        report = exc.exception.report
        self.assertEqual(report["status"], "configuration")
        self.assertNotIn(self.root.name, json.dumps(report) + str(exc.exception))

    def test_refuse_ambiguous_or_incomplete_registration(self):
        for name, pins in (("synthetic", self.pins), ("duplicate", self.pins), ("incomplete", {}),
                           ("invalid", dict(self.pins, xp2="not-a-digest")), ("../leak", self.pins)):
            with self.subTest(name=name), self.assertRaises(ValueError):
                rt.register_profile(name, pins)

    def test_replaced_while_reading(self):
        with patch.object(rt, "_signature", side_effect=[1, 2]):
            self.assertEqual(rt._read(self.root, rt.FILES["xp2"][0]), ("unstable", None))


if __name__ == "__main__":
    unittest.main()
