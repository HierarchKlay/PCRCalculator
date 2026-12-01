"""Operator regressions on an illustrative frame axis and HTTP protocol tests on a local stub."""

import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from mzq_search.evaluate import evaluate
from mzq_search.operators import propose


def reorder(operations):
    return {"operator": "reorder_slots", "operations": operations}


class OperatorTests(unittest.TestCase):
    def test_four_slots_with_repeated_role(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "demo.json"
        request, = json.loads(path.read_text(encoding="utf-8-sig"))
        original = deepcopy(request)
        operations = [[1, 4], [2, 3], [2, 4], [4, 3]]
        candidates = propose(request, reorder(operations))
        self.assertEqual(len(candidates), 12)
        self.assertEqual(len({json.dumps(c.request, sort_keys=True) for c in candidates}), 12)
        self.assertEqual(candidates[0].id, "baseline")
        self.assertEqual(candidates[0].request, original)
        slots = [2010, 2012, 2018, 2018.001]
        for c in candidates:
            lanes = c.request["UBExecTimeList"]
            self.assertEqual(sorted(lanes[i-1][j-1] for i, j in operations), slots)
            restored = deepcopy(c.request)
            for i, j in operations:
                restored["UBExecTimeList"][i-1][j-1] = original["UBExecTimeList"][i-1][j-1]
            self.assertEqual(restored, original)
        self.assertEqual(request, original)

    def test_block_shift_preserves_same_frame_rank_and_locked_inputs(self):
        request = {"UBExecTimeList": [[10, 20], [10.001]], "BattleTime": 1}
        recipe = {"operator": "shift_block", "operations": [[1, 1], [2, 1]], "offsets": [-12, 5, 10, 11]}
        results = propose(request, recipe)
        self.assertEqual([c.request["UBExecTimeList"] for c in results],
                         [[[10, 20], [10.001]], [[15, 20], [15.001]]])


class ScoringProtocolTests(unittest.TestCase):
    """Only verifies the /simulate contract, never models game damage."""

    def setUp(self):
        self.payloads = []
        self.wrong_seed = False
        self.adjusted = False
        self.bonuses = {}
        test = self

        class Stub(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                batch = json.loads(body)
                test.payloads.append((self.path, batch))
                response = []
                for item in batch:
                    seed = item["Settings"]["RandomSeed"]
                    trace = [[101], [206.001]]
                    bonus = 7 if test.adjusted and item["UBExecTimeList"][0] == [2] else 0
                    bonus += test.bonuses.get((seed, tuple(tuple(lane) for lane in item["UBExecTimeList"])), 0)
                    response.append({
                        "Success": True, "CurrentSeed": seed + int(test.wrong_seed),
                        "PlayerList": item["PlayerList"], "Result": 2,
                        "OnceResult": {"currentDamage": 1000 + seed + bonus, "randomSeed": seed},
                        "Stats": {"TotalDamage": 1000 + seed + bonus, "UBTime": trace}
                    })
                raw = json.dumps(response).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.endpoint = f"http://127.0.0.1:{self.server.server_port}"
        fixture = {"PlayerList": [{"unitId": 1}, {"unitId": 2}],
                   "Settings": {"RandomSeed": 0}, "UBExecTimeList": [[1], [2]]}
        self.candidates = propose(fixture, reorder([[1, 1], [2, 1]]))

    def close_server(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def test_paired_scoring_trace_and_tie(self):
        result = evaluate(self.candidates, [11, 12], self.endpoint, 4, batch_size=3)
        self.assertEqual(result["winner_id"], "baseline")
        self.assertEqual(result["simulation_count"], 4)
        self.assertEqual([len(batch) for _, batch in self.payloads], [3, 1])
        for path, batch in self.payloads:
            self.assertEqual(path, "/simulate")
            for item in batch:
                self.assertTrue(item["Settings"]["UseFixedRandomSeed"])
                self.assertEqual(item["RepeatCount"], 1)
                self.assertTrue(item["NeedOnceResult"])
                self.assertTrue(item["CalcStats"] & 2)
        self.assertEqual([item["delta_vs_baseline"] for item in result["trials"]], [0] * 4)
        self.assertEqual(result["trials"][0]["actual_ub_frames"], [[101], [206.001]])
        self.assertEqual(self.candidates[0].request["Settings"], {"RandomSeed": 0})
        self.adjusted = True
        improved = evaluate(self.candidates, [11, 12], self.endpoint, 4)
        self.assertEqual(improved["winner_id"], self.candidates[1].id)
        self.assertEqual(improved["standings"][0]["mean_delta_vs_baseline"], 7)

    def test_cli_adapts_second_stage_then_independently_validates_frozen_axis(self):
        original = self.candidates[0].request
        recipe = {
            "schema": 1, "budget": 12, "search_seeds": [11, 12],
            "validation_seeds": [31, 32], "stages": [
                reorder([[1, 1], [2, 1]]),
                {"operator": "shift_block", "operations": [[1, 1]], "offsets": [3]},
            ]
        }
        for seed in recipe["search_seeds"]:
            self.bonuses[(seed, ((2,), (1,)))] = 7
            self.bonuses[(seed, ((5,), (1,)))] = 12
        for seed in recipe["validation_seeds"]:
            self.bonuses[(seed, ((1,), (2,)))] = 20
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            baseline_file, recipe_file, out = root/"input.json", root/"recipe.json", root/"run"
            baseline_file.write_text(json.dumps([original]), encoding="utf-8")
            recipe_file.write_text(json.dumps(recipe), encoding="utf-8")
            run = subprocess.run(
                [sys.executable, "-m", "mzq_search", "run", str(baseline_file), str(recipe_file),
                 "--endpoint", self.endpoint, "--out", str(out)],
                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=10
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            report = json.loads((out/"report.json").read_text(encoding="utf-8"))
            frozen, = json.loads((out/"frozen.json").read_text(encoding="utf-8"))
            first_winner, = json.loads((out/"stage_1_winner.json").read_text(encoding="utf-8"))
            self.assertEqual(first_winner["UBExecTimeList"], [[2], [1]])
            self.assertEqual(frozen["UBExecTimeList"], [[5], [1]])
            self.assertEqual(report["status"], "complete")
            self.assertEqual(report["completed_simulations"], 12)
            for stage in report["stages"]:
                self.assertEqual(stage["seeds"], [11, 12])
            self.assertEqual(report["validation"]["seeds"], [31, 32])
            self.assertEqual(report["validation"]["winner_id"], "baseline")
            self.assertEqual(report["validation"]["standings"][1]["mean_delta_vs_baseline"], -20)
            self.assertEqual([len(batch) for _, batch in self.payloads], [4, 4, 4])

    def test_bad_seed_does_not_receive_a_score(self):
        self.wrong_seed = True
        with self.assertRaisesRegex(RuntimeError, "seed"):
            evaluate(self.candidates, [11], self.endpoint, 2)

    def test_budget_rejection_before_http(self):
        with self.assertRaises(ValueError):
            evaluate(self.candidates, [11, 12], self.endpoint, 3)
        self.assertEqual(self.payloads, [])


if __name__ == "__main__":
    unittest.main()
