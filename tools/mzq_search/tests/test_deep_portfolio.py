import unittest
from unittest.mock import patch

from test_optimize import POOL, PRIVATE_FRAME, controller_result, template
from mzq_search.optimize import fingerprint, optimize
from mzq_search.search_sim import Simulations


class ProtectedConstructionTests(unittest.TestCase):
    def run_case(self, mode, *, budget=150, inner=28, **kwargs):
        calls, saved = [], {}

        def transport(url, requests, timeout):
            calls.extend((q["Settings"]["RandomSeed"], q, "frozen" in saved) for q in requests)
            return [controller_result(q) for q in requests]

        sim = Simulations("http://localhost", budget)
        with patch("mzq_search.search_sim._run_batch", side_effect=transport):
            result = optimize(
                template(),
                mode,
                sim,
                pool=POOL,
                teams=4,
                rounds=2,
                width=2,
                moves=6,
                holdout=3,
                confirm=2,
                inner_budget=inner,
                checkpoint=saved.update,
                **kwargs,
            )
        self.assertEqual(sim.used, len(calls))
        self.assertLessEqual(sim.used, budget)
        return result, calls, saved

    def test_cold_starts_get_independent_seeds_and_protected_confirmation(self):
        for mode in ("neighbors", "pool"):
            with self.subTest(mode=mode):
                report, calls, saved = self.run_case(mode, genesis=True)
                stage = [s for s in report["stages"] if s["stage"] == "protected-construction"][0]
                children = stage["children"]
                self.assertEqual(len(children), 2)
                self.assertNotEqual(children[0]["team"], children[1]["team"])
                if mode == "neighbors":
                    self.assertEqual(children[0]["team"], report["baseline_team"])
                validated = {s["sha256"] for s in report["shortlist"]}
                self.assertEqual(len(validated), len(report["shortlist"]))
                self.assertIn(fingerprint(saved["baseline"][0]), validated)
                self.assertIn(stage["outer_leader_sha256"], validated)
                seeds = [c["seed"] for c in children]
                hold = {p["seed"] for p in report["holdout"]["paired"]}
                self.assertEqual(len(set(seeds)), 2)
                self.assertTrue(
                    set(seeds).isdisjoint(
                        hold | set(report["confirm_seeds"]) | {report["discovery_seed"]}
                    )
                )
                self.assertEqual(hold, {seed for seed, q, frozen in calls if frozen})
                for child in children:
                    self.assertIn(child["proposal_sha256"], validated)
                    played = [q for seed, q, _ in calls if seed == child["seed"]]
                    self.assertEqual(child["simulations"], len(played))
                    self.assertLessEqual(len(played), child["cap"])
                    self.assertEqual(
                        sorted(p["unitId"] for p in played[0]["PlayerList"]), list(child["team"])
                    )
                    self.assertTrue(all(played[0]["SetToggles"]))
                    self.assertTrue(all(not row for row in played[0]["UBExecTimeList"]))
                    self.assertTrue(
                        all(PRIVATE_FRAME not in row for q in played for row in q["UBExecTimeList"])
                    )

    def test_one_slot_for_constrained_roster_or_budget(self):
        for opts in [dict(swaps=0), dict(budget=70)]:
            with self.subTest(opts=opts):
                r, _, _ = self.run_case("neighbors", **opts)
                stage = [s for s in r["stages"] if s["stage"] == "protected-construction"][0]
                self.assertEqual(len(stage["children"]), 1)

    def test_impossible_and_misplaced_budgets_fail_before_first_simulation(self):
        opts = dict(width=2, confirm=2, holdout=2, inner_budget=50)
        with patch("mzq_search.search_sim._run_batch") as transport:
            with self.assertRaisesRegex(ValueError, "budget"):
                optimize(template(), "pool", Simulations("http://localhost", 65), pool=POOL, **opts)
            with self.assertRaisesRegex(ValueError, "inner_budget"):
                optimize(template(), "construct", Simulations("http://localhost", 300), **opts)
            transport.assert_not_called()
