import unittest
from copy import deepcopy

from mzq_search.replay_diff import compare_replays


def fixture():
    hit = dict(Frame=30, SourceUnitId=42, SkillId=421, ActionId=42101,
               TargetUnitId=1, TargetPartsIndex=-1, DamageTypeName="ATK",
               Damage=10, IsCritical=False, RemainingHp=100)
    tp = dict(Frame=35, SourceUnitId=1, SkillId=101, ActionId=10101,
              TargetUnitId=2, SetEnergyTypeName="BY_CHANGE_ENERGY",
              EnergyBefore=900, EnergyAfter=1000, EnergyCap=1000,
              AppliedDelta=100, OverflowDelta=25, CrossedReady=True)
    return {
        "Success": True, "Result": 2, "BattleFrames": 99, "CurrentSeed": 7,
        "PlayerList": [{"unitId": 1, "level": 100}, {"unitId": 2, "level": 90}],
        "EnemyList": [{"unitId": 42, "enemyid": 42002}], "TeamSkill": "MP107",
        "Stats": {
            "UBTime": [[40.001], [40]], "TpChangeEvents": [tp],
            "HitTraceEvents": [hit, dict(hit, Frame=60)],
            "SkillExecEvents": [dict(StartFrame=15, EndFrame=30, UnitId=42, SkillId=421, ActionId=42101)],
        },
    }


class ReplayDiffTests(unittest.TestCase):
    def setUp(self):
        self.a = fixture()
        self.b = deepcopy(self.a)

    def report(self):
        return compare_replays(self.a, self.b)

    def test_identical_and_not_mutated(self):
        r = self.report()
        self.assertEqual(r["comparability"]["status"], "matched_response_fields")
        self.assertEqual(r["first_observed"], {"full": None, "structure": None})
        self.assertEqual(r["streams"]["hit"]["full"]["common_prefix_events"], 2)
        self.assertEqual(self.a, fixture())
        self.assertEqual(self.b, self.a)

    def test_same_frame_ub_ordinal_uses_unit_identity(self):
        self.b["Stats"]["UBTime"] = [[40], [40.001]]
        r = self.report()["streams"]["actual_ub"]["full"]["first_difference"]
        self.assertEqual(r["frame"], 40)
        self.assertEqual(r["baseline"], {"Frame": 40, "Order": 0, "UnitIds": [2]})
        self.assertEqual(r["candidate"]["UnitIds"], [1])
        self.b["Stats"]["UBTime"] = [[40], [40]]
        # An exact tie without an ordinal has no reported internal order.
        self.assertEqual(self.report()["streams"]["actual_ub"]["full"]["first_difference"]
                         ["candidate"]["UnitIds"], [1, 2])

    def test_structure_and_values_find_distinct_earliest_frames(self):
        hits = self.b["Stats"]["HitTraceEvents"]
        hits[0]["Damage"] = 11
        hits[1]["TargetPartsIndex"] = 2
        r = self.report()
        self.assertEqual(r["first_observed"]["full"], {"frame": 30, "streams": ["hit"]})
        self.assertEqual(r["first_observed"]["structure"], {"frame": 60, "streams": ["hit"]})
        self.assertEqual(r["streams"]["hit"]["structure"]["common_prefix_events"], 1)
        self.assertEqual(r["streams"]["hit"]["structure"]["first_difference"]["fields"], ["TargetPartsIndex"])

    def test_ready_flow_and_tied_channels(self):
        tp = self.b["Stats"]["TpChangeEvents"][0]
        tp.update(Frame=30, EnergyBefore=150, EnergyAfter=275, AppliedDelta=125,
                  OverflowDelta=0, CrossedReady=False)
        self.b["Stats"]["HitTraceEvents"][0]["TargetUnitId"] = 2
        r = self.report()
        self.assertCountEqual(r["first_observed"]["structure"]["streams"], ["tp_flow", "hit"])
        self.assertEqual(r["streams"]["tp_ready"]["full"]["first_difference"]["frame"], 35)
        self.assertEqual(r["streams"]["tp_ready"]["candidate_count"], 0)

    def test_death_evidence_and_censoring(self):
        self.a["Stats"]["HitTraceEvents"][1]["RemainingHp"] = 0
        self.a["Stats"]["HitTraceEvents"].append(dict(self.a["Stats"]["HitTraceEvents"][1], Frame=64))
        self.b.update(Result=1, BattleFrames=55)
        self.b["Stats"]["HitTraceEvents"].pop()
        r = self.report()["streams"]
        self.assertEqual(r["first_observed_ko"]["baseline_count"], 1)
        d = r["first_observed_ko"]["full"]["first_difference"]
        self.assertTrue(d["after_shorter_battle"])
        self.assertEqual(d["baseline"], {"Frame": 60, "TargetUnitId": 1})
        self.assertEqual(r["battle_end"]["full"]["first_difference"]["frame"], 55)

    def test_missing_uncollected_or_malformed_tables_are_unknown(self):
        self.b["Stats"]["HitTraceEvents"] = []
        del self.b["Stats"]["SkillExecEvents"]
        del self.b["Stats"]["TpChangeEvents"][0]["CrossedReady"]
        self.b["Stats"]["UBTime"] = [[40]]
        r = self.report()["streams"]
        for key in ("hit", "first_observed_ko", "skill_start", "tp_ready", "actual_ub"):
            self.assertEqual(r[key], {"status": "unavailable", "unavailable_sides": ["candidate"]})
        self.assertEqual(r["tp_flow"]["status"], "compared")
        self.assertEqual(r["battle_end"]["status"], "compared")

    def test_context_guards_and_recorded_player_config(self):
        for key, value in (
            ("Success", False), ("CurrentSeed", 9), ("OnceResult", {"randomSeed": 8}),
            ("Result", False), ("BattleFramesList", [50, 99]), ("Validation", {"Checked": True}),
            ("PlayerList", self.a["PlayerList"][::-1]), ("TeamSkill", "MP108"),
            ("PlayerList", [{"unitId": 1, "level": 99}, self.a["PlayerList"][1]]),
            ("EnemyList", [{"unitId": 42, "enemyid": 42005}]),
        ):
            with self.subTest(key=key):
                r = compare_replays(self.a, dict(self.b, **{key: value}))
                self.assertEqual(r["comparability"]["status"], "blocked")
                self.assertTrue(r["comparability"]["reasons"])
                self.assertEqual(r["streams"], {})

    def test_validation_exposes_different_boss_start_hp(self):
        self.a["Validation"] = {"Checked": True, "Ok": True, "MainInitialCurrentHp": 50}
        self.b["Validation"] = dict(self.a["Validation"], MainInitialCurrentHp=100)
        self.assertEqual(self.report()["comparability"]["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
