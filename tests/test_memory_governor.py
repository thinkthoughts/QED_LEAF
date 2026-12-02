"""The memory governor over the per-module replay (qed_leaf/gate/memgov.py), from cluster job 16762 (2026-11-29).

128 replay shards ran side by side on the Riemann Hypothesis development; five of them climbed past 150-300 GB each
and the node's OOM killer took the advisory kernels beside them. The governor pauses the heaviest shard below a low
watermark of available memory and, above a high one, resumes the lightest paused shard once no heavy one is running:
light shards first, heavy ones one at a time, smallest first (the policy that pausing the lightest instead locked job
16788, and that the operator then applied by hand). Nothing is killed and no judgement depends on it.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from qed_leaf.gate.memgov import GIB, SIGCONT, SIGSTOP, MemoryGovernor, default_watermarks, group_rss_bytes, meminfo


class FakeNode:
    """Available memory and per-group RSS the test sets by hand; signals are recorded, never sent."""

    def __init__(self, available: int):
        self.available = available
        self.rss: dict[int, int] = {}
        self.signals: list[tuple[int, int]] = []
        self.now = 1000.0

    def governor(self, low=100 * GIB, high=200 * GIB) -> MemoryGovernor:
        return MemoryGovernor(low, high, poll_seconds=5, available=lambda: self.available,
                              rss=lambda pgids: {p: self.rss.get(p, 0) for p in pgids},
                              signal_group=lambda pgid, sig: self.signals.append((pgid, sig)),
                              enabled=True, clock=lambda: self.now)


class PauseResumeTests(unittest.TestCase):
    def setUp(self):
        self.node = FakeNode(available=500 * GIB)
        self.gov = self.node.governor()
        for i, rss in enumerate((300 * GIB, 150 * GIB, 20 * GIB)):
            self.gov.register(f"replay-{i:03d}", 1000 + i)
            self.node.rss[1000 + i] = rss

    def test_plenty_of_memory_changes_nothing(self):
        self.gov.tick()
        self.assertEqual(self.node.signals, [])
        self.assertEqual(self.gov.pauses, 0)

    def test_below_the_low_watermark_the_heaviest_running_shard_is_paused_one_per_tick(self):
        self.node.available = 50 * GIB
        self.gov.tick()
        self.assertEqual(self.node.signals, [(1000, SIGSTOP)])        # the 300 GB one, not the 20 GB one
        self.gov.tick()
        self.assertEqual(self.node.signals[-1], (1001, SIGSTOP))      # then the 150 GB one
        self.assertEqual(self.gov.pauses, 2)
        self.assertGreater(self.gov.pressure_seconds, 0)

    def test_one_shard_always_keeps_running(self):
        self.node.available = 1 * GIB
        for _ in range(5):
            self.gov.tick()
        stops = [s for s in self.node.signals if s[1] == SIGSTOP]
        self.assertEqual(len(stops), 2)
        self.assertNotIn((1002, SIGSTOP), stops)                       # the lightest keeps going, and finishes

    def test_above_the_high_watermark_the_lightest_paused_shard_resumes_once_no_heavy_one_runs(self):
        self.node.available = 50 * GIB
        self.gov.tick(); self.gov.tick()                                      # 1000 and 1001 paused; 1002 (20 GB) runs on
        self.node.available = 150 * GIB                                       # between the watermarks: hold
        self.gov.tick()
        self.assertEqual(len(self.node.signals), 2)
        self.node.now += 60
        self.node.available = 400 * GIB
        self.gov.tick()
        self.assertEqual(self.node.signals[-1], (1001, SIGCONT))      # the lighter of the two paused, 150 GB, first
        self.gov.tick()
        self.assertEqual(len(self.node.signals), 3, "one heavy shard at a time: 1000 waits while 1001 runs")
        self.node.now += 60
        self.gov.unregister("replay-001")                                     # 1001 finished
        self.gov.tick()
        self.assertEqual(self.node.signals[-1], (1000, SIGCONT))
        self.assertAlmostEqual(self.gov.paused_seconds, 180, delta=1)        # 60 s for 1001, 120 s for 1000
        facts = self.gov.facts()
        self.assertEqual(facts["per_shard"]["replay-001"]["pauses"], 1)
        self.assertEqual(facts["pauses"], 2)

    def test_a_running_shard_above_the_low_watermark_counts_as_heavy(self):
        self.node.available = 50 * GIB
        self.gov.tick()                                                       # 1000 paused; 1001 (150 GB) and 1002 run
        self.node.available = 400 * GIB
        self.gov.tick()
        self.assertEqual(len(self.node.signals), 1, "1001 holds 150 GB, above the 100 GB mark: nothing resumes beside it")
        self.node.rss[1001] = 30 * GIB
        self.gov.tick()
        self.assertEqual(self.node.signals[-1], (1000, SIGCONT))

    def test_stop_resumes_everything_still_paused(self):
        self.node.available = 50 * GIB
        self.gov.tick(); self.gov.tick()
        self.gov.stop()
        conts = {s[0] for s in self.node.signals if s[1] == SIGCONT}
        self.assertEqual(conts, {1000, 1001})

    def test_unregistering_a_paused_shard_resumes_it_and_keeps_its_history(self):
        self.node.available = 50 * GIB
        self.gov.tick()                                                       # 1000 paused
        self.node.now += 30
        self.gov.unregister("replay-000")
        self.assertEqual(self.node.signals[-1], (1000, SIGCONT))
        self.assertEqual(self.gov.facts()["per_shard"]["replay-000"], {"pauses": 1, "paused_seconds": 30.0})

    def test_a_vanished_process_group_is_no_error(self):
        def refuse(pgid, sig):
            raise ProcessLookupError(pgid)
        gov = MemoryGovernor(100 * GIB, 200 * GIB, available=lambda: 1 * GIB, rss=lambda p: {x: 0 for x in p},
                             signal_group=refuse, enabled=True)
        gov.register("a", 1); gov.register("b", 2)
        gov.tick()
        self.assertEqual(gov.pauses, 0)
        self.assertTrue(any("could not stop" in e for e in gov.events))

    def test_pressure_is_counted_for_the_evidence(self):
        self.node.available = 10 * GIB
        self.gov.tick(); self.gov.tick()
        facts = self.gov.facts()
        self.assertEqual(facts["pressure_seconds"], 10)
        self.assertEqual(facts["min_available_mb"], 10 * 1024)

    def test_disabled_governor_never_starts_a_thread(self):
        gov = MemoryGovernor(1, 2, enabled=False)
        gov.start()
        self.assertIsNone(gov._thread)
        self.assertFalse(gov.facts()["enabled"])


class WatermarkTests(unittest.TestCase):
    def test_defaults_are_a_tenth_of_the_node_and_twice_that(self):
        self.assertEqual(default_watermarks(1500 * GIB), (150 * GIB, 300 * GIB))

    def test_small_machines_keep_at_least_four_gib(self):
        self.assertEqual(default_watermarks(16 * GIB), (4 * GIB, 8 * GIB))

    def test_the_environment_overrides_in_mb(self):
        low, high = default_watermarks(1500 * GIB, {"QEDLEAF_MEM_LOW_MB": "65536", "QEDLEAF_MEM_HIGH_MB": "131072"})
        self.assertEqual((low, high), (64 * GIB, 128 * GIB))

    def test_a_high_mark_not_above_the_low_one_is_doubled(self):
        low, high = default_watermarks(1500 * GIB, {"QEDLEAF_MEM_LOW_MB": "65536", "QEDLEAF_MEM_HIGH_MB": "1000"})
        self.assertEqual((low, high), (64 * GIB, 128 * GIB))

    def test_garbage_falls_back(self):
        self.assertEqual(default_watermarks(1500 * GIB, {"QEDLEAF_MEM_LOW_MB": "lots"}), (150 * GIB, 300 * GIB))


class ProcParsingTests(unittest.TestCase):
    def test_meminfo_in_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "meminfo")
            path.write_text("MemTotal:       1583598492 kB\nMemAvailable:    170377992 kB\nHugePages_Total:       0\n",
                            encoding="ascii")
            info = meminfo(str(path))
        self.assertEqual(info["MemTotal"], 1583598492 * 1024)
        self.assertEqual(info["MemAvailable"], 170377992 * 1024)
        self.assertEqual(info["HugePages_Total"], 0)
        self.assertEqual(meminfo("/nonexistent/meminfo"), {})

    def test_group_rss_sums_the_processes_of_each_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            # pid, pgid, resident pages; a command name with spaces and parentheses, as /proc prints it
            for pid, pgid, pages in ((10, 10, 100), (11, 10, 50), (20, 20, 7), (30, 99, 1000)):
                d = proc / str(pid)
                d.mkdir()
                (d / "stat").write_text(f"{pid} (lake env (x) y) S 1 {pgid} {pgid} 0 -1 4194560 0 0 0 0 0 0 0 0 20 0 1 0 0\n")
                (d / "statm").write_text(f"{pages * 2} {pages} 0 0 0 0 0\n")
            (proc / "self").mkdir()
            (proc / "not-a-pid").write_text("")
            sizes = group_rss_bytes([10, 20, 42], str(proc))
        import os
        try:
            page = os.sysconf("SC_PAGE_SIZE")
        except (AttributeError, ValueError, OSError):
            page = 4096
        self.assertEqual(sizes, {10: 150 * page, 20: 7 * page, 42: 0})


if __name__ == "__main__":
    unittest.main()
