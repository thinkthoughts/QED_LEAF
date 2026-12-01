"""`replay-shards`: given module lists replayed one process at a time, each with the node's memory, on the Gate's
own build; a record, not a verdict (cluster job 16788, whose six heavy shards could not share a node)."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from qed_leaf.gate import cli, pipeline
from qed_leaf.gate.evidence import Evidence
from qed_leaf.gate.runner import Limits, ProcessRecord

REPORT = {"modules": 2, "checked": 2, "constants": 10, "rejected": [], "resources": [], "errors": []}
PROGRESS_OK = "\n".join(["QED_LEAF_REPLAY_PROGRESS start 1/2 A", "QED_LEAF_REPLAY_PROGRESS done 1/2 A constants=4 peak_kb=100",
                         "QED_LEAF_REPLAY_PROGRESS start 2/2 B", "QED_LEAF_REPLAY_PROGRESS done 2/2 B constants=6 peak_kb=200"])


def _gate(tmp: Path, shards, memory_mb, level="private"):
    """A GateRun past its build, without a profile or a manifest: only what the replay-shards branch touches."""
    g = pipeline.GateRun.__new__(pipeline.GateRun)
    g.run_dir = tmp / "run"
    g.work = g.run_dir / "work"
    g.work.mkdir(parents=True)
    g.toolchain_bin = str(tmp / "tb")
    g.limits = Limits(wall_seconds=100, memory_mb=4096, output_bytes=16 * 1024 * 1024)
    g.replay_shards = shards
    g.replay_memory_mb = memory_mb
    g.replay_level = level
    g.evidence = Evidence(profile_id="p", profile_digest="d")
    g.records = []
    g._lock = threading.RLock()
    g.started = datetime.now(timezone.utc)
    g.invocation = "abc"
    g.profile_path = tmp / "p.json"
    g.env = {}
    g.lean_threads = None
    return g


class ReplayShardsBranchTests(unittest.TestCase):
    def _run(self, shards, memory_mb, outcomes, level="private"):
        """``outcomes``: shard name -> (exit code, stdout, stderr) of the fake replay process."""
        seen = []

        def fake_run(command, cwd, limits, spec, **kwargs):
            name = spec["QEDLEAF_REPLAY_ARGS"].removeprefix("qedleaf-replay-").removesuffix(".json")
            seen.append((name, command, limits.memory_mb, json.loads((cwd / spec["QEDLEAF_REPLAY_ARGS"]).read_text()),
                         spec.get("QEDLEAF_REPLAY_LEVEL")))
            code, out, progress = outcomes[name]
            # the driver appends its progress to the file the Gate named, under the writable .lake
            target = cwd / spec["QEDLEAF_REPLAY_PROGRESS"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(progress + ("\n" if progress else ""), encoding="utf-8")
            return ProcessRecord(command, code, None, out, "", 12.5, max_rss_kb=777, cpu_seconds=3.0)

        with tempfile.TemporaryDirectory() as tmp:
            g = _gate(Path(tmp), shards, memory_mb, level)
            with mock.patch.object(pipeline, "run", fake_run), \
                 mock.patch.object(pipeline.GateRun, "_install_adapter", lambda self, *a, **k: True), \
                 mock.patch.object(pipeline.GateRun, "_spec", lambda self, env=None, **k: env):
                summary = g._replay_shards_only()
            on_disk = json.loads((g.run_dir / "replay-shards.json").read_text(encoding="utf-8"))
            evidence = json.loads((g.run_dir / "evidence.json").read_text(encoding="utf-8"))
            logs = sorted(p.name for p in g.run_dir.glob("*.log")) + sorted(p.name for p in g.run_dir.glob("*.progress"))
        return summary, on_disk, evidence, logs, seen

    def test_each_shard_runs_alone_with_the_given_memory_and_is_judged_on_its_own(self):
        summary, on_disk, evidence, logs, seen = self._run(
            [("055", ["A", "B"]), ("068", ["C"])], 1250000,
            {"055": (0, "QED_LEAF_REPLAY=" + json.dumps(REPORT), PROGRESS_OK),
             "068": (137, "", "QED_LEAF_REPLAY_PROGRESS start 1/1 C")})
        self.assertEqual(summary["status"], "replay-shards")
        self.assertEqual(summary["memory_mb"], 1250000)
        self.assertEqual([s for s, *_ in seen], ["055", "068"], "one process per shard, in order")
        for _, command, memory_mb, args, level in seen:
            self.assertEqual(command[3:5], ["-M", "1250000"])
            self.assertEqual(memory_mb, 1250000, "the override reaches the runner's limits too")
            self.assertEqual(level, "private", "leanchecker's view unless asked otherwise")
        self.assertEqual(summary["import_level"], "private")
        self.assertEqual(seen[0][3], {"modules": ["A", "B"]})
        ok, killed = summary["shards"]
        self.assertEqual((ok["shard"], ok["state"], ok["modules_done"], ok["report"]["constants"]), ("055", "accepted", 2, 10))
        self.assertEqual((killed["shard"], killed["state"], killed["modules_done"], killed["exit_code"]), ("068", "oom", 0, 137))
        self.assertEqual(killed["last_progress"], "QED_LEAF_REPLAY_PROGRESS start 1/1 C", "the module a killed shard was on")
        self.assertEqual(on_disk["shards"], summary["shards"])
        self.assertEqual([s["shard"] for s in evidence["invocation"]["replay_shards"]], ["055", "068"])
        self.assertEqual(len(evidence["invocation"]["process_records"]), 2)
        self.assertEqual(logs, ["01-replay-055.log", "02-replay-068.log", "replay-055.progress", "replay-068.progress"],
                         "step logs, and each shard's progress file kept with the run")
        self.assertNotIn("certificates", summary, "a record, not a verdict")

    def test_without_an_override_the_profiles_memory_limit_is_used(self):
        summary, _, _, _, seen = self._run([("x", ["A"])], None, {"x": (0, "QED_LEAF_REPLAY=" + json.dumps({**REPORT, "modules": 1, "checked": 1}), "")})
        self.assertEqual(summary["memory_mb"], 4096)
        self.assertEqual(seen[0][1][3:5], ["-M", "4096"])
        self.assertEqual(summary["shards"][0]["state"], "accepted")

    def test_the_import_level_reaches_the_driver_and_the_record(self):
        """`--import-level exported` replays against the view the compiler had of a module's imports (unexposed
        definitions opaque) instead of leanchecker's private view; the summary, the file and the evidence say so."""
        for level in ("private", "exported"):
            report = {**REPORT, "modules": 1, "checked": 1, "level": level, "not_module_system": 0}
            summary, on_disk, evidence, _, seen = self._run([("103", ["A"])], 1250000,
                                                            {"103": (0, "QED_LEAF_REPLAY=" + json.dumps(report), "")}, level=level)
            self.assertEqual([s[4] for s in seen], [level])
            self.assertEqual((summary["import_level"], on_disk["import_level"]), (level, level))
            self.assertEqual(evidence["invocation"]["replay_import_level"], level)
            self.assertEqual((summary["shards"][0]["state"], summary["shards"][0]["report"]["level"]), ("accepted", level))

    def test_a_shard_that_covered_fewer_modules_than_listed_is_not_accepted(self):
        summary, *_ = self._run([("y", ["A", "B", "C"])], None,
                                {"y": (0, "QED_LEAF_REPLAY=" + json.dumps(REPORT), PROGRESS_OK)})
        self.assertEqual(summary["shards"][0]["state"], "crash")
        self.assertIn("2 of the 3 modules", summary["shards"][0]["diagnostic"])


class ShardFileTests(unittest.TestCase):
    def test_the_gates_own_args_file_and_a_plain_list_are_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate_file = Path(tmp) / "qedleaf-replay-055.json"
            gate_file.write_text(json.dumps({"modules": ["A.B", "C"]}), encoding="utf-8")
            plain = Path(tmp) / "heavy.json"
            plain.write_text(json.dumps(["D"]), encoding="utf-8")
            self.assertEqual(cli.load_shard(gate_file), ("055", ["A.B", "C"]))
            self.assertEqual(cli.load_shard(plain), ("heavy", ["D"]))

    def test_anything_else_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ({"modules": []}, {"closure": ["A"]}, "A", [1, 2], [""]):
                path = Path(tmp) / "bad.json"
                path.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ValueError, msg=repr(bad)):
                    cli.load_shard(path)


class SigkillThroughLakeTests(unittest.TestCase):
    def test_lakes_137_is_the_childs_sigkill_and_therefore_oom(self):
        rec = ProcessRecord(["lake", "env", "lean"], 137, None, "", "", 1.0)
        self.assertEqual(pipeline._failed_state(rec), "oom")
        state, diagnostic, _ = pipeline.replay_verdict(3, [(rec, None)])
        self.assertEqual(state, "oom")
        self.assertIn("reported nothing", diagnostic)


if __name__ == "__main__":
    unittest.main()
