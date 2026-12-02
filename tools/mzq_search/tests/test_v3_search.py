from copy import deepcopy
import unittest
from unittest.mock import patch

from mzq_search.optimize import optimize
from mzq_search.refinement import equivalent, freeze_observed, toggle_one
from mzq_search.search_sim import Simulations
from test_optimize import controller_result, POOL, template


class SearchV3Tests(unittest.TestCase):
    def test_freeze_only_completed_trajectory_and_preserve_enemy_row(self):
        request = template()
        request["UBExecTimeList"] = [[300], [600], [], [500], [], [450]]
        request["SetToggles"] = [True, True, True, True, False]
        request["IsAutoMode"] = True
        result = controller_result(request)
        canonical = freeze_observed(request, result)
        self.assertEqual(canonical["UBExecTimeList"][-1], [450])
        self.assertEqual(canonical["SetToggles"], [False] * 5)
        self.assertTrue(equivalent(result, controller_result(canonical)))
        changed = deepcopy(result)
        changed["Stats"]["UBTime"][1].append(650)
        self.assertFalse(equivalent(result, changed))
        self.assertIsNone(freeze_observed(request, dict(result, BattleFrames=2400, Result=1)))
        self.assertIsNotNone(freeze_observed(request, dict(result, BattleFrames=2400, Result=0)))

    def test_toggle_one_keeps_other_lanes_including_unexecuted_tail(self):
        request = template()
        request["UBExecTimeList"] = [[100, 5000], [300], [], [200], [300], [888]]
        request["SetToggles"] = [False, True, False, False, False]
        before = deepcopy(request)
        changed = toggle_one(request, controller_result(request))
        self.assertEqual(len(changed), 3)
        for _, candidate in changed:
            lanes = [i for i in range(5) if candidate["SetToggles"][i] != request["SetToggles"][i]]
            self.assertEqual(len(lanes), 1)
            for lane, row in enumerate(candidate["UBExecTimeList"]):
                self.assertEqual(row, [] if lane == lanes[0] else before["UBExecTimeList"][lane])
        self.assertEqual(request, before)

    def test_cold_self_refinement_uses_its_own_axis_and_budget(self):
        request = template()
        sim = Simulations("http://localhost", 160)
        snapshots = {}
        with patch(
            "mzq_search.search_sim._run_batch",
            side_effect=lambda url, jobs, t: [controller_result(q) for q in jobs],
        ):
            report = optimize(
                request,
                "construct",
                sim,
                width=3,
                moves=10,
                rounds=4,
                holdout=3,
                confirm=2,
                checkpoint=snapshots.update,
            )
        stages = {s["stage"]: s for s in report["stages"]}
        self.assertIn("survival-starts", stages)
        self.assertIn("self-polish", stages)
        self.assertLessEqual(sim.used, sim.budget)
        self.assertEqual(len(report["holdout"]["paired"]), 3)
        self.assertEqual(report["holdout"]["winner_unknown_ko_status"], 3)

    def test_feasible_training_root_is_saved_as_a_playable_input(self):
        q = template()
        checkpoints = {}

        def response(r):
            result = controller_result(r)
            result["Stats"]["HitTraceEvents"] = [
                {
                    "Frame": 120,
                    "TargetUnitId": 1,
                    "SourceUnitId": 900,
                    "Damage": 10,
                    "RemainingHp": 100,
                    "DamageTypeName": "ATK",
                }
            ]
            return result

        sim = Simulations("http://localhost", 45)
        with patch(
            "mzq_search.search_sim._run_batch",
            side_effect=lambda u, jobs, t: [response(x) for x in jobs],
        ):
            report = optimize(
                q,
                "construct",
                sim,
                width=2,
                moves=3,
                rounds=1,
                holdout=2,
                confirm=1,
                preserve_actions=True,
                checkpoint=checkpoints.update,
            )
        self.assertEqual(len(checkpoints["survival_start"]), 1)
        self.assertEqual(report["holdout"]["winner_known_no_ko"], 2)
        self.assertNotEqual(checkpoints["survival_start"][0]["UBExecTimeList"], q["UBExecTimeList"])

    def test_stale_character_build_rejected_before_any_simulation(self):
        q = template()
        profiles = {"units": {str(p["unitId"]): {"build": {"level": p["level"]}} for p in POOL}}
        profiles["units"]["1"]["build"]["level"] += 1
        engine = Simulations("http://localhost", 500)
        with self.assertRaisesRegex(ValueError, "unit 1.*level"):
            optimize(q, "pool", engine, pool=POOL, mechanisms=profiles)
        self.assertEqual(engine.used, 0)
