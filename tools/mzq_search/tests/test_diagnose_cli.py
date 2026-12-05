import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class DiagnoseCommandTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.trace = {
            "Success": True, "Result": 0, "BattleFrames": 100, "CurrentSeed": 25,
            "PlayerList": [{"unitId": 10}], "EnemyList": [{"unitId": 20}],
            "Stats": {"HitTraceEvents": [{"Frame": 99, "ActionId": 17}]},
        }

    def file(self, name, obj):
        path = self.directory / name
        path.write_text(json.dumps(obj), encoding="utf-8")
        return path

    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-m", "mzq_search", "diagnose", *args],
                              cwd=Path(__file__).resolve().parents[1],
                              capture_output=True, text=True)

    def test_checks_and_comparison_on_archived_responses(self):
        baseline = self.file("a.json", [self.trace])
        candidate = self.file("b.json", {**self.trace, "Stats": {}})
        spec = self.file("checks.json", {"checks": [
            {"name": "last hit", "from_frame": 98, "event": {"kind": "hit", "action_id": 17}}
        ]})
        out = self.directory / "report.json"
        run = self.run_cli(baseline, "--candidate", candidate, "--checks", spec, "--out", out)
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["checks"]["baseline"][0]["status"], "pass")
        self.assertEqual(report["checks"]["candidate"][0]["status"], "unknown")
        self.assertEqual(report["comparison"]["comparability"]["status"], "matched_response_fields")
        self.assertNotEqual(report["response_sha256"]["baseline"], report["response_sha256"]["candidate"])

    def test_compact_cli_reports_unavailable_channels_and_requires_candidate(self):
        baseline = self.file("one.json", self.trace)
        matched = self.run_cli(baseline, "--candidate", baseline, "--compact")
        self.assertEqual(matched.returncode, 0, matched.stderr)
        data = json.loads(matched.stdout)
        self.assertIn("response_sha256", data)
        self.assertNotIn("comparison", data)
        self.assertEqual(data["compact_comparison"]["streams"]["buff"]["unavailable"], ["baseline", "candidate"])
        self.assertNotEqual(self.run_cli(baseline, "--compact").returncode, 0)

    def test_different_seed_and_invalid_invocations(self):
        baseline = self.file("a.json", self.trace)
        candidate = self.file("b.json", {**self.trace, "CurrentSeed": 13})
        run = self.run_cli(baseline, "--candidate", candidate)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["comparison"]["comparability"]["status"], "blocked")
        self.assertNotEqual(self.run_cli(baseline).returncode, 0)
        request = self.file("request.json", {"PlayerList": [{"unitId": 10}]})
        self.assertNotEqual(self.run_cli(request, "--candidate", candidate).returncode, 0)
        self.assertNotEqual(self.run_cli(baseline, "--candidate", candidate, "--out", baseline).returncode, 0)
        self.assertEqual(json.loads(baseline.read_text()), self.trace)
