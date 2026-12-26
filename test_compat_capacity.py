"""Synthetic D task receipts only. No service, worker or game required."""
from pathlib import Path
import unittest
from unittest.mock import mock_open, patch

import compat_capacity as cap


A = "1700000000000000000-aaaaaa"
B = "1700000001000000000-bbbbbb"


def plan(**changes):
    params = dict(players=8, restart=False, available=16000, headroom=20000,
                  state={}, pending=0, allowed=16, retail=False, playing=False)
    return cap.budget(**dict(params, **changes))


class Capacity(unittest.TestCase):
    def test_profiles_and_worker_limit(self):
        self.assertEqual(plan()["default_profiles"]["night"]["fit_batches"], 4)
        self.assertEqual(plan(allowed=1)["suggested_new_batches"], 1)
        self.assertEqual(plan()["batch_reserve_mib"], 2560)
        self.assertEqual(plan(players=2, restart=True)["batch_reserve_mib"], 1280)
        with self.assertRaises(ValueError):
            plan(restart=True)

    def test_client_floor_and_play_advice(self):
        self.assertEqual(plan()["suggested_new_seats"], 16)
        self.assertEqual(plan(playing=True)["suggested_new_seats"], 8)
        self.assertEqual(plan(retail=True, available=3959)["suggested_new_batches"], 0)
        self.assertEqual(plan(retail=True, headroom=11007)["fit_before_pending"], 0)
        self.assertEqual(plan(playing=True, available=3960, headroom=11008)["fit_before_pending"], 1)

    def test_displayed_limits_match_queue_admission(self):
        for retail in (True, False):
            row = plan(retail=retail)
            ram = row["next_batch_min_available_mib"]
            commit = row["next_batch_min_commit_headroom_mib"]
            self.assertTrue(cap.d_queue.admit(8, ram, commit, 0, retail))
            self.assertFalse(cap.d_queue.admit(8, ram - 1, commit, 0, retail))
            self.assertFalse(cap.d_queue.admit(8, ram, commit - 1, 0, retail))

    def test_active_slots_and_reserved_memory(self):
        state = dict(profile="night", slots=[[1], [2]], running=[dict(reserved_mib=1024)])
        self.assertEqual(plan(state=state)["suggested_new_batches"], 1)
        self.assertEqual(plan(state=state, playing=True)["suggested_new_batches"], 0)
        self.assertEqual(plan(state=state, available=4607)["fit_before_pending"], 0)
        self.assertEqual(plan(state=state, available=4608)["fit_before_pending"], 1)
        self.assertEqual(plan(state=dict(state, draining=True))["suggested_new_batches"], 0)
        self.assertEqual(plan(state=state, pending=1)["suggested_new_batches"], 0)


class Receipts(unittest.TestCase):
    def test_old_queue_wait_includes_freeze(self):
        row = dict(started=1700000002., ended=1700000003., request={})
        self.assertEqual(cap.timing(A, row)["freeze_and_wait_s"], 2)
        self.assertIsNone(cap.timing(A, row)["queue_wait_s"])
        row["request"]["submitted"] = 1700000001.5
        self.assertEqual(cap.timing(A, row)["queue_wait_s"], .5)
        row["request"]["submitted"] = 1700000002.1
        with self.assertRaises(ValueError):
            cap.timing(A, row)

    def test_batch_overlap_is_independent_of_live_seats(self):
        first = dict(started=1, ended=5, intervals_ns=[(20, 40), (30, 41)])
        other = dict(started=3, ended=7, intervals_ns=[(41, 65), (50, 70)])
        self.assertEqual(cap.concurrency([first, other]), (2, 2))
        other["intervals_ns"] = [(31, 65), (39, 70)]
        self.assertEqual(cap.concurrency([first, other]), (2, 4))
        # Repeated performance-counter readings across boots must not add seats.
        other["started"] = 5
        self.assertEqual(cap.concurrency([first, other]), (1, 2))

    def test_cache_difference_requires_a_matching_key(self):
        events = [dict(status="miss", key="a", elapsed_s=3), dict(status="hit", key="b", elapsed_s=1)]
        self.assertFalse(cap.cache_stats(events)["same_key_comparisons"])
        events += [dict(status="hit", key="a", elapsed_s=5), dict(status="hit", key="a", elapsed_s=3)]
        comparison, = cap.cache_stats(events)["same_key_comparisons"]
        self.assertEqual(comparison["difference_s"], -1)

    def test_job_id_and_run_path(self):
        with self.assertRaises(ValueError):
            cap.report([A, A])
        with self.assertRaises(ValueError):
            cap.report(["../other"])
        with patch.object(Path, "open", mock_open(read_data="somewhere-else\n")):
            with self.assertRaises(ValueError):
                cap.run_dir(Path("runs/d-queue"), A)

    @patch.object(Path, "exists", return_value=True)
    @patch.object(Path, "read_bytes", return_value=b'{"status":"passed","exit_code":0}')
    @patch.object(cap, "verified")
    def test_overlap_threshold_and_nonadditive_memory(self, verified, *_):
        def sample(queue, job, result):
            return (dict(run=job, started=1, ended=3, elapsed_s=2, queue_wait_s=None,
                         freeze_and_wait_s=.25, intervals_ns=[(10, 30), (20, 31)],
                         private_before_release_mib=100 if job == A else 110), [], [])

        verified.side_effect = sample
        result = cap.report([A, B], 4)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["per_batch_private_before_release_mib"]["max"], 110)
        self.assertEqual(result["execution_span_s"], 2)
        self.assertIsNone(result["queue_wait_s"])
        missed = cap.report([A, B], 5)
        self.assertEqual(missed["status"], "FAIL")
        self.assertFalse(missed["overlap_met"])
        verified.side_effect = [sample(None, A, None)] * 2
        self.assertEqual(cap.report([A, B])["status"], "FAIL")

    def test_failed_or_pending_is_never_counted(self):
        with patch.object(Path, "exists", lambda file: file.suffix == ".pending"):
            self.assertEqual(cap.report([A])["status"], "PENDING")
        with patch.object(Path, "exists", return_value=True), \
             patch.object(Path, "read_bytes", return_value=b'{"status":"failed"}'):
            result = cap.report([A])
            self.assertEqual(result["status"], "FAIL")
            self.assertEqual(result["verified_batches"], 0)


if __name__ == "__main__":
    unittest.main()
