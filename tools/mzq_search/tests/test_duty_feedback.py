import unittest
from unittest.mock import patch

from mzq_search.duty_feedback import observe_duties, repair_swaps, validate_duties
from mzq_search.optimize import optimize
from mzq_search.roster import RosterSpace
from mzq_search.search_sim import Simulations
from test_optimize import POOL, controller_result, template


def provider(uid):
    return {"unit": uid, "check": {"event": {"kind": "tp", "target_unit_id": 1,
                        "source_unit_id": uid, "crossed_ready": True}, "by_frame": 200}}


def catalog(candidates=(5, 6, 8)):
    return {"schema": 1, "duties": [{"name": "early charge", "requires": [1], "enemy_ids": [900],
                                     "providers": [provider(uid) for uid in candidates]}]}


def trace(ids, success=(), incomplete=()):
    # An unrelated row proves that the TP channel was collected in this replay.
    rows = [{"Frame": 45, "TargetUnitId": 1, "SourceUnitId": 1, "CrossedReady": True}]
    rows += [{"Frame": 183, "TargetUnitId": 1, "SourceUnitId": uid, "CrossedReady": True} for uid in success]
    rows += [{"Frame": 108, "TargetUnitId": 1, "SourceUnitId": uid} for uid in incomplete]
    return {"Success": True, "PlayerList": [{"unitId": i} for i in ids],
            "EnemyList": [{"unitId": 900}], "Stats": {"TpChangeEvents": rows}}


class DutyTests(unittest.TestCase):
    def setUp(self):
        self.spec = catalog()
        self.team = (1, 2, 3, 4, 5)
        self.space = RosterSpace(POOL, self.team, locked=[1], excluded=[6], max_swaps=1)

    def observe(self, response):
        return observe_duties(self.spec, response, self.space.units)[0]

    def test_status_tracks_assignment_encounter_and_missing_channels(self):
        self.assertEqual(self.observe(trace(self.team))["status"], "fail")
        self.assertEqual(self.observe(trace(self.team, [5]))["providers"][0]["frames"], [183])
        team = [1, 2, 3, 5, 6]
        self.assertEqual(self.observe(trace(team, incomplete=[6]))["status"], "unknown")
        self.assertEqual(self.observe(trace(team, success=[5], incomplete=[6]))["status"], "pass")
        self.assertEqual(self.observe(trace([1, 2, 3, 4, 7]))["reason"], "no_declared_qualified_provider")
        self.assertEqual(self.observe(trace([2, 3, 4, 5, 6]))["reason"], "missing_required_teammate")
        self.assertEqual(self.observe(dict(trace(team), EnemyList=[]))["status"], "unknown")
        self.assertEqual(self.observe(dict(trace(team), EnemyList=[{"unitId": 902}]))["reason"], "different_encounter")
        self.assertEqual(self.observe(dict(trace(team), Stats={}))["status"], "unknown")

    def test_single_swap_respects_account_constraints_and_ignores_unknowns(self):
        seen = [self.team]
        def suggest(row):
            return repair_swaps(self.spec, {self.team: {"duties": [row]}}, [self.team], self.space, seen, 3)
        self.assertEqual(suggest(self.observe(trace(self.team, incomplete=[5]))), [])
        self.assertEqual(suggest(self.observe(trace(self.team, [5]))), [])
        result = suggest(self.observe(trace(self.team)))
        self.assertEqual([p["child"] for p in result], [(1, 2, 3, 4, 8)])
        seen.append(result[0]["child"])
        self.assertEqual(suggest(self.observe(trace(self.team))), [])
        seen.clear()
        self.spec["duties"][0]["providers"][-1]["min_build"] = {"level": 99}
        self.assertEqual(suggest(self.observe(trace(self.team))), [])

    def test_validation_happens_before_any_simulation(self):
        q = template()
        s = Simulations("http://localhost", 80)
        for spec in ({"schema": True, "duties": []}, catalog([5, 5]), catalog([])):
            with self.assertRaises(ValueError):
                optimize(q, "pool", s, pool=POOL, duty_checks=spec)
        spec = catalog()
        spec["duties"][0]["providers"][0]["check"]["event"]["croosed_ready"] = True
        with self.assertRaisesRegex(ValueError, "unknown"):
            validate_duties(spec)
        spec = catalog()
        del spec["duties"][0]["providers"][0]["check"]["event"]["source_unit_id"]
        with self.assertRaisesRegex(ValueError, "identify its provider"):
            validate_duties(spec)
        with self.assertRaisesRegex(ValueError, "duty_checks"):
            optimize(q, "construct", s, duty_checks=catalog())
        self.assertEqual(s.used, 0)

    def test_failed_control_redirects_next_team_and_rechecks_frozen_solution(self):
        spec = catalog()
        seen = []
        saved = {}
        def oracle(url, requests, timeout):
            responses = []
            for q in requests:
                seed = q["Settings"]["RandomSeed"]
                seen.append((seed, "frozen" in saved))
                r = controller_result(q)
                team = [p["unitId"] for p in r["PlayerList"]]
                details = trace(team, success=[8] if 8 in team else [])
                if q.get("CalcStats") == 383:
                    r["Stats"].update(details["Stats"])
                r["EnemyList"] = details["EnemyList"]
                responses.append(r)
            return responses
        sim = Simulations("http://localhost", 110)
        with patch("mzq_search.search_sim._run_batch", side_effect=oracle):
            r = optimize(template(), "neighbors", sim, pool=POOL, duty_checks=spec, excluded=[6],
                         locked=[1, 2, 3, 4], teams=2, inner_budget=12,
                         width=2, moves=4, rounds=2, confirm=2, holdout=3,
                         survival_starts=False, checkpoint=saved.update)
        stage = next(s for s in r["stages"] if s["stage"] == "duty-feedback")
        self.assertEqual(stage["status"], "proposed")
        repair, = stage["repairs"]
        self.assertEqual((repair["removed"], repair["added"], repair["child_provider_status"]),
                         (5, 8, "pass"))
        self.assertEqual([o["duties"][0]["status"] for o in stage["observations"]], ["fail", "pass"])
        self.assertEqual(stage["seed"], r["discovery_seed"])
        deep = next(s for s in r["stages"] if s["stage"] == "protected-construction")
        self.assertEqual([child["team"] for child in deep["children"]], [repair["parent"], repair["child"]])
        self.assertEqual([child["cap"] for child in deep["children"]], [12, 12])
        self.assertEqual([c["outer_seed_duties"][0]["status"] for c in deep["children"]], ["fail", "pass"])
        for p in r["holdout"]["paired"]:
            self.assertEqual(p["baseline_duties"][0]["status"], "fail")
            self.assertEqual(p["winner_duties"][0]["status"], "pass")
        self.assertEqual({p["seed"] for p in r["holdout"]["paired"]}, {seed for seed, frozen in seen if frozen})
        self.assertLessEqual(sim.used, sim.budget)

    def test_two_seat_run_preserves_original_team_if_probes_are_unknown(self):
        def run(duties):
            with patch("mzq_search.search_sim._run_batch",
                       side_effect=lambda u, qs, t: [controller_result(q) for q in qs]):
                return optimize(template(), "neighbors", Simulations("http://localhost", 60),
                                pool=POOL, duty_checks=duties, teams=2, width=2, rounds=1,
                                moves=2, confirm=1, holdout=1, survival_starts=False)
        plain, checked = run(None), run(catalog())
        self.assertEqual([t["team"] for t in plain["teams"]], [t["team"] for t in checked["teams"]])
        self.assertEqual(next(s for s in checked["stages"] if s["stage"] == "duty-feedback")["repairs"], [])

    def test_missing_full_logs_never_reserve_a_repair(self):
        for mode in ("pool", "neighbors"):
            with self.subTest(mode=mode):
                sim = Simulations("http://localhost", 66)
                with patch("mzq_search.search_sim._run_batch",
                           side_effect=lambda u, qs, t: [controller_result(q) for q in qs]):
                    r = optimize(template(), mode, sim, pool=POOL, duty_checks=catalog(),
                                 teams=3, width=2, moves=3, rounds=1, confirm=1, holdout=2,
                                 survival_starts=False)
                stage = next(s for s in r["stages"] if s["stage"] == "duty-feedback")
                self.assertEqual(stage["status"], "no_observed_failure")
                self.assertEqual(stage["repairs"], [])
                self.assertEqual(r["screened_teams"], 3)
                self.assertLessEqual(sim.used, sim.budget)
