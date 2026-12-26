from collections import Counter
import hashlib
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import compat_receipt as receipt
import compat_runtime as runtime
import compat_suite as suite


class TestSuite(TestCase):
    def test_named_scenarios(self):
        rows = [suite.catalog(key) for key in suite.EVENTS]
        self.assertEqual(sum(x["checks"] for x in rows), 411)
        self.assertEqual(sum(x["steps"] for x in rows), 462)
        counts = sum((Counter(r["categories"]) for r in rows[:-1]), Counter())
        for key, minimum in dict(city=30, building=35, modifier=50, unit=40, plot=35, religion=25,
                                 research=30, diplomacy=30, event=50, multiplayer=25).items():
            self.assertGreaterEqual(counts[key], minimum)
        self.assertGreaterEqual(rows[-1]["checks"], 20)

    def test_scenario_commands(self):
        import d_lab
        for key in list(suite.EVENTS)[:-1]:
            args = d_lab.parse(suite.build_args(key, Path("."))[1:])
            self.assertEqual(args.require_event, suite.required(key))
            steps = d_lab.scenario(args)
            self.assertEqual(sum(r["name"].startswith("user-") for r in steps), suite.catalog(key)["steps"])
            self.assertTrue(args.settle and args.state_detail and args.actions)
            self.assertEqual(2, args.players)

    def test_receipt(self):
        pins = runtime.PROFILES[runtime.REFERENCE]
        data = {Path(name).name: pins[k] for k, (name, _, _) in runtime.FILES.items()}
        data["DebugGameplay.sqlite"] = "d"*64
        worker = dict(hashes=data, sources={"compat_receipt.py": "test"},
                      extensions={"hashes":{"runtime/congress.lua":pins["congress"]}})
        encoded = json.dumps({k: ("present",v) for k, v in pins.items()},
                             sort_keys=True, separators=(",", ":")).encode()
        stamp = dict(profile=runtime.REFERENCE, fingerprint=hashlib.sha256(encoded).hexdigest(), receipt=2)
        db = {k:"a"*64 for k in ("schema","digest","rules","ordered_types","map_types")}
        db["binding"] = receipt.bind(db, data["DebugGameplay.sqlite"])
        receipt.verify(stamp, worker, db, {"map_types": "a"*64})
        for bad in (None, dict(stamp,profile="test"), dict(stamp,fingerprint="b"*64), dict(stamp,receipt=4)):
            with self.assertRaises(ValueError):
                receipt.verify(bad, worker, db)
        with self.assertRaises(ValueError):
            receipt.verify(stamp, worker, db, {"map_types":"b"*64})
        with self.assertRaises(ValueError):
            receipt.verify(stamp, worker, dict(db, schema="c"*64))
        with self.assertRaises(ValueError):
            receipt.verify(stamp, worker, {k:v for k,v in db.items() if k!="binding"})
        data["DebugGameplay.sqlite"] = "e"*64
        with self.assertRaises(ValueError):
            receipt.verify(stamp, worker, db)

    def test_catalog_never_executes_native(self):
        with patch("subprocess.run", side_effect=AssertionError):
            for key in suite.EVENTS:
                self.assertGreater(suite.catalog(key)["checks"], 0)

    def test_reject_mixed_duel_inputs(self):
        rows = [dict(scenario=k, batch=k) for k in ("units", "solo", "events")]
        with patch.object(suite, "duel_baseline", side_effect=[("a",), ("a",)]):
            suite.check_baselines(rows)
        with patch.object(suite, "duel_baseline", side_effect=[("a",), ("b",)]):
            with self.assertRaisesRegex(ValueError, "Different dual-seat"):
                suite.check_baselines(rows)

    def test_duel_baseline_binds_save_host_and_data(self):
        project = dict(manifest="v", source={"save":"a"}, db={"binding":"b"}, db_cache=False)
        worker = dict(save={"turn":1}, hashes={"host":"c"}, sources={"file":"d"})
        meta = dict(code={"runner":"e"}, seed=0)
        def snapshot():
            with patch("d_report.read", side_effect=[project, worker, meta]):
                return suite.duel_baseline(Path("."))
        original = snapshot()
        project["db_cache"] = True
        self.assertEqual(original, snapshot())
        for obj in (project, worker, meta):
            for key in obj.keys() - {"db_cache"}:
                old = obj[key]
                obj[key] = "changed"
                self.assertNotEqual(original, snapshot())
                obj[key] = old

    def test_play_mode(self):
        import compat_capacity, d_queue
        self.assertEqual(d_queue.PROFILES["play"],1)
        state = dict(profile="play",slots=[[1]],running=[])
        r = compat_capacity.budget(2,False,4096,9000,state,0,8,False,False)
        self.assertTrue(r["protect_play"])
        self.assertEqual(0,r["suggested_new_batches"])
        self.assertEqual(9472,r["next_batch_min_commit_headroom_mib"])
        with patch.object(d_queue,"live",return_value=dict(profile="work")), self.assertRaises(RuntimeError):
            d_queue.main(["start","--profile","play"])
