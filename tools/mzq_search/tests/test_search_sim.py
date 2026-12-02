import copy
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading
import unittest
from unittest.mock import patch

from mzq_search.search_sim import Simulations


def search_request(**settings):
    return dict(
        {
            "PlayerList": [{"unitId": i} for i in [4, 1, 3, 5, 2]],
            "Settings": {"RandomSeed": 100, "extra": [1]},
            "SetToggles": [True] * 5,
        },
        **settings,
    )


def engine_result(request):
    roster = sorted(request["PlayerList"], key=lambda p: p["unitId"])
    seed = request["Settings"]["RandomSeed"]
    stats = {"TotalDamage": 42, "UBTime": [[p["unitId"]] for p in roster]}
    if request["CalcStats"] == 383:
        stats["HitTraceEvents"] = [{"TargetUnitId": 2}]
    return {
        "CurrentSeed": seed,
        "PlayerList": roster,
        "Success": True,
        "Stats": stats,
        "OnceResult": {"currentDamage": 42},
        "Result": 2,
        "BattleFrames": 5399,
    }


class SearchSimulationTests(unittest.TestCase):
    def test_http_path_statistics_tiers_dedup_and_input_ownership(self):
        observed = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                observed.append((self.path, payload))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps([engine_result(q) for q in payload]).encode())

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                sim = Simulations(f"http://127.0.0.1:{server.server_port}", 3, batch_size=2)
                q = search_request()
                original = copy.deepcopy(q)
                first = sim.many([(q, 8), (q, 9), (q, 8)], detailed=True)
                self.assertEqual([r["CurrentSeed"] for r in first], [8, 9, 8])
                first[0]["Stats"]["UBTime"][0].append(123)
                self.assertEqual(first[2]["Stats"]["UBTime"][0], [1])
                self.assertEqual(
                    first[1]["PlayerList"], sorted(q["PlayerList"], key=lambda u: u["unitId"])
                )
                self.assertTrue(first[0]["Stats"]["HitTraceEvents"])
                second = sim.many([(q, 8), (dict(q, RepeatCount=3, CalcStats=0), 4)])
                self.assertNotIn("HitTraceEvents", second[0]["Stats"])
                self.assertEqual(second[0]["Stats"]["UBTime"][0], [1])
                self.assertEqual(sim.many([(q, 8)], detailed=True)[0], first[2])
                self.assertEqual(q, original)
                self.assertEqual(sim.used, 3)
                with self.assertRaisesRegex(ValueError, "budget"):
                    sim.many([(q, 4)], detailed=True)
                self.assertEqual(sim.used, 3)
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual([p for p, _ in observed], ["/simulate"] * 2)
        self.assertEqual([[q["CalcStats"] for q in batch] for _, batch in observed], [[383, 383], [3]])
        self.assertTrue(
            all(
                q["Settings"]["UseFixedRandomSeed"] and q["RepeatCount"] == 1
                for _, batch in observed
                for q in batch
            )
        )

    @patch(
        "mzq_search.search_sim._run_batch",
        side_effect=lambda _, qs, timeout: [engine_result(q) for q in qs],
    )
    def test_roster_permutation_only_when_controllers_are_lane_neutral(self, batch):
        for controls in (
            {"IsAutoMode": True, "SetToggles": [False] * 5},
            {"IsSetMode": True, "SetToggles": None},
            {"SetToggles": [True] * 5},
        ):
            sim = Simulations("http://localhost", 1)
            self.assertEqual(len(sim.many([(search_request(**controls), 5)])), 1)
        for controls in (
            {"SetToggles": [True, True, False, True, True]},
            {"UBExecTimeList": [[60], [], [], [], [], []]},
            {"IsSemanMode": True},
            {"SemanUBExecTimeList": [[1]]},
            {"UseSequenceUB": True},
            {"EventControls": [[1, 300, 31, 1]]},
            {"SetToggles": [False] * 5},
        ):
            sim = Simulations("http://localhost", 1)
            with self.subTest(controls=controls), self.assertRaisesRegex(RuntimeError, "order"):
                sim.many([(search_request(**controls), 5)])

    @patch("mzq_search.search_sim._run_batch")
    def test_budget_counts_submissions_and_invalid_response_does_not_enter_cache(self, batch):
        sim = Simulations("http://localhost/simulate", 2)
        q = search_request()
        with self.assertRaisesRegex(ValueError, "budget"):
            sim.many([(q, k) for k in range(3)])
        batch.assert_not_called()
        batch.side_effect = lambda _, qs, timeout: [dict(engine_result(r), CurrentSeed=-1) for r in qs]
        with self.assertRaisesRegex(RuntimeError, "seed"):
            sim.many([(q, 9)])
        batch.side_effect = lambda _, qs, timeout: [engine_result(r) for r in qs]
        self.assertEqual(sim.many([(q, 9)])[0]["CurrentSeed"], 9)
        self.assertEqual(sim.used, 2)
        self.assertEqual(sim.many([]), [])
