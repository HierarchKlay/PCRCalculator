import unittest
from copy import deepcopy

from mzq_search.replay_compact import compact_compare
from test_replay_diff import fixture


class CompactReplayTests(unittest.TestCase):
    def setUp(self):
        self.a = fixture()
        self.a["Stats"]["BuffDebuffEvents"] = [{
            "StartFrame": 10, "EndFrame": 30, "SourceUnitId": 1, "TargetUnitId": 2, "SkillId": 5,
            "ActionId": 50, "BuffParamKindName": "ATK", "IsBuff": True, "Value": 10.5,
            "IsActiveAtBattleEnd": False,
        }]
        self.b = deepcopy(self.a)

    def stream(self, name):
        return compact_compare(self.a, self.b)["streams"][name]

    def test_localizes_late_missing_damage_despite_early_shift(self):
        hits = self.b["Stats"]["HitTraceEvents"]
        hits[0]["Frame"] += 1
        hits[1]["Damage"] -= 2
        for hit in hits:
            hit["RemainingHp"] -= 5
        ex, = self.stream("hit")["examples"]
        self.assertEqual(ex["damage_delta"], -2)
        self.assertEqual(ex["first_timing"], {"ordinal": 1, "frames": [30, 31]})
        self.assertEqual(ex["first_effect"], {"ordinal": 2, "frames": [60, 60], "fields": {"Damage": [10, 8]}})

    def test_table_order_between_actors_and_exact_ub_ties(self):
        for trace in (self.a, self.b):
            hits = trace["Stats"]["HitTraceEvents"]
            hits[1].update(Frame=30, SourceUnitId=2)
        self.b["Stats"]["HitTraceEvents"].reverse()
        r = self.stream("hit")
        self.assertEqual(r["changed_groups"], 0)
        self.assertEqual(r["first_group_order_change"]["ordinal"], 1)
        self.a["Stats"]["UBTime"] = [[40, 60], [40]]
        self.b["Stats"]["UBTime"] = [[40, 60], [40.001]]
        r = self.stream("ub")
        ex, = r["examples"]
        self.assertEqual(ex["units"], [2])
        self.assertEqual(ex["first_effect"]["fields"], {"Order": [0, 1]})
        self.assertEqual(r["first_group_order_change"]["sides"][0]["units"], [1, 2])

    def test_buff_duration_target_active_endpoint_and_tp_crossing(self):
        a = self.a["Stats"]["BuffDebuffEvents"][0]
        b = self.b["Stats"]["BuffDebuffEvents"][0]
        b.update(StartFrame=12, EndFrame=32)
        self.assertNotIn("first_effect", self.stream("buff")["examples"][0])
        b.update(TargetUnitId=1, Value=12.5)
        fields = self.stream("buff")["examples"][0]["first_effect"]["fields"]
        self.assertEqual(fields, {"TargetUnitId": [2, 1], "Value": [10.5, 12.5]})
        for row in (a, b):
            row.update(EndFrame=-1, IsActiveAtBattleEnd=True)
        self.assertEqual(self.stream("buff")["examples"][0]["first_effect"]["fields"]["ObservedDurationFrames"], [90, 88])
        self.b["Stats"]["TpChangeEvents"][0].update(AppliedDelta=80, CrossedReady=False)
        fields = self.stream("tp")["examples"][0]["first_effect"]["fields"]
        self.assertEqual(fields, {"AppliedDelta": [100, 80], "CrossedReady": [True, False]})

    def test_no_partial_claim_from_malformed_or_absent_tables(self):
        self.b["Stats"]["BuffDebuffEvents"][0]["EndFrame"] = None
        self.b["Stats"]["HitTraceEvents"] = []
        self.assertEqual(self.stream("buff"), {"unavailable": ["candidate"]})
        self.assertEqual(self.stream("hit"), {"unavailable": ["candidate"]})
        self.b["CurrentSeed"] += 1
        r = compact_compare(self.a, self.b)
        self.assertEqual(r["comparability"]["status"], "blocked")
        self.assertNotIn("streams", r)

    def test_truncation_counts_all_groups_and_prioritizes_effects(self):
        a = self.a["Stats"]["HitTraceEvents"]
        a[:] = [dict(a[0], Frame=20 + i, SkillId=i) for i in range(8)]
        self.b["Stats"]["HitTraceEvents"] = [dict(hit, Frame=hit["Frame"] + 1) for hit in a]
        self.b["Stats"]["HitTraceEvents"][-1]["Damage"] += 4
        r = self.stream("hit")
        self.assertEqual(r["changed_groups"], 8)
        self.assertEqual([s["skill"] for s in r["examples"]], [7, 0, 1])
