from copy import deepcopy
import unittest
from unittest.mock import patch

from mzq_search.field_deadline import propose
from mzq_search.optimize import optimize
from mzq_search.search_sim import Simulations


def template():
    return {
        "PlayerList": [{"unitId": i} for i in range(1, 6)],
        "BattleTime": 5,
        "UBExecTimeList": [[12, 266.001, 270], [], [], [], [], [42.002]],
    }


def battle(q):
    # Deliberately use a nonstandard first delay, cadence, lifetime and horizon.
    # The oracle awards exactly the observed hits and ignores fractional tie ranks.
    gates = q["UBExecTimeList"][0]
    if q.get("IsAutoMode") or (q.get("SetToggles") or [False])[0]:
        gates = [12, 266, 270]
    frames = list(map(int, gates))
    hits = []
    for cast in frames:
        for index in range(6):
            f = cast + 8 + index * 13
            if f <= 299:
                for part in (2, 3):
                    hits.append(dict(Frame=f, SourceUnitId=1, TargetUnitId=91, SkillId=8, ActionId=82,
                                     ActionTypeName="ATTACK_FIELD", TargetPartsIndex=part, Damage=1))
    return dict(
        Success=True, CurrentSeed=q.get("Settings", {}).get("RandomSeed", 10),
        PlayerList=q["PlayerList"], EnemyList=[{"unitId": 91}], Result=2, BattleFrames=299,
        OnceResult={"currentDamage": len(hits)},
        Stats=dict(TotalDamage=len(hits), UBTime=[frames, [], [], [], []], HitTraceEvents=hits,
                   SkillExecEvents=[dict(UnitId=1, SkillId=8, ActionId=81, StartFrame=f, EndFrame=f+1)
                                    for f in frames],
                   TpChangeEvents=[dict(TargetUnitId=1, SkillId=8, SetEnergyTypeName="BY_USE_SKILL",
                                        Frame=f) for f in frames]))


class FieldDeadlineTests(unittest.TestCase):
    def test_overlapping_but_distinct_phases_and_two_parts(self):
        q = template()
        before = deepcopy(q)
        label, trial, evidence = propose(q, battle(q), limit=1)[0]
        self.assertEqual(q, before)
        self.assertTrue(label.startswith("field-deadline-"))
        self.assertEqual(trial["UBExecTimeList"], [[12, 261.001, 265], [], [], [], [], [42.002]])
        self.assertEqual(evidence["forecast"], [
            dict(cast=266, delay=8, period=13, observed_ticks=2, last_tick=287, projected_tick=300,
                 parts=[2, 3], witnessed_ticks=6),
            dict(cast=270, delay=8, period=13, observed_ticks=2, last_tick=291, projected_tick=304,
                 parts=[2, 3], witnessed_ticks=6),
        ])
        self.assertEqual(battle(trial)["Stats"]["TotalDamage"] - battle(q)["Stats"]["TotalDamage"], 4)

    def test_shared_phase_no_unique_owner_and_natural_expiry(self):
        q = template()
        q["UBExecTimeList"][0] = [12, 272]  # same phase even if the earlier field probably expired
        self.assertEqual(propose(q, battle(q)), [])
        q["UBExecTimeList"][0] = [12, 223]  # all six ticks already occurred before timeout
        self.assertEqual(propose(q, battle(q)), [])

    def test_gaps_duplicate_parts_and_unrelated_hits_do_not_supply_next_tick(self):
        q = template()
        r = battle(q)
        hits = r["Stats"]["HitTraceEvents"]
        for h in hits.copy():
            # No witnessed 3rd tick of this action on this target.
            if 33 < h["Frame"] < 250:
                h["ActionId"] = 7
        self.assertEqual(propose(q, r), [])
        r = battle(q)
        for h in r["Stats"]["HitTraceEvents"].copy():
            if h["Frame"] in (274, 278):
                r["Stats"]["HitTraceEvents"].append(h)
        self.assertEqual(propose(q, r), [])

    def test_queued_cast_or_incomplete_observations_skip(self):
        q = template()
        r = battle(q)
        for change in (
            lambda q, r: q["UBExecTimeList"][0].__setitem__(0, 10),
            lambda q, r: q.update(IsAutoMode=True),
            lambda q, r: q.update(SetToggles=[True, False, False, False, False]),
            lambda q, r: r.update(BattleFrames=260),
            lambda q, r: r.update(Result=0),
            lambda q, r: r.update(Success=False),
            lambda q, r: r.update(Validation={"Checked": True, "Ok": False}),
            lambda q, r: r["Stats"].pop("SkillExecEvents"),
            lambda q, r: r["Stats"].pop("HitTraceEvents"),
            lambda q, r: r["Stats"]["HitTraceEvents"][0].pop("Frame"),
            lambda q, r: r["Stats"]["TpChangeEvents"].pop(),
            lambda q, r: r["Stats"]["HitTraceEvents"].append({"TargetUnitId": 1, "RemainingHp": 0}),
        ):
            base, trace = deepcopy(q), deepcopy(r)
            change(base, trace)
            self.assertEqual(propose(base, trace), [])
        self.assertEqual(propose(q, r, limit=0), [])

    def test_integrated_improve_scores_and_validates_within_budget(self):
        q = template()
        sim = Simulations("http://localhost", 30)
        files = {}
        with patch("mzq_search.search_sim._run_batch", side_effect=lambda u, qs, t: [battle(q) for q in qs]):
            report = optimize(q, "improve", sim, field_deadline=True, width=1, rounds=1,
                              moves=4, confirm=1, holdout=2, checkpoint=files.update)
        tested = next(s["field_deadline_trials"] for s in report["stages"] if s["stage"] == "axis")
        self.assertEqual(len(tested), 1)
        self.assertEqual(tested[0]["damage"], 24)
        self.assertEqual(tested[0]["forecast"][0]["parts"], [2, 3])
        self.assertLessEqual(sim.used, 30)
        self.assertGreaterEqual(report["holdout"]["delta_mean"], 4)
        self.assertEqual(len(report["holdout"]["paired"]), 2)

    def test_cold_construction_can_freeze_its_own_axis_and_use_same_operator(self):
        q = template()
        q["UBExecTimeList"][0] = [99]  # private initial manual axis must be discarded
        sim = Simulations("http://localhost", 150)
        with (
            patch("mzq_search.search_sim._run_batch", side_effect=lambda u, qs, t: [battle(q) for q in qs]),
            patch("mzq_search.optimize.neighbors", return_value=[]),
            patch("mzq_search.optimize.segment_moves", return_value=[]),
        ):
            report = optimize(q, "construct", sim, field_deadline=True, survival_starts=False,
                              width=1, rounds=1, moves=4, confirm=1, holdout=2)
        polish = next(s for s in report["stages"] if s["stage"] == "self-polish")
        self.assertTrue(polish["equivalent_on_training_seed"])
        self.assertEqual(polish["selected_field_deadline"]["forecast"][0]["period"], 13)
        self.assertGreater(polish["after"], polish["before"])
        self.assertTrue(report["winner_label"].startswith("polish/field-deadline-"))
        self.assertLessEqual(sim.used, sim.budget)
