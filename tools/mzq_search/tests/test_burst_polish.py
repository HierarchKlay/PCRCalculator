import unittest
from copy import deepcopy

from mzq_search.burst_polish import propose


def fixture():
    request = {
        "PlayerList": [{"unitId": 1}, {"unitId": 2}],
        "SetToggles": [False, True],
        "UBExecTimeList": [[100.001, 300], [120, 150], [180]],
        "Settings": {"other": [True]},
    }
    hit = {
        "Frame": 110,
        "SourceUnitId": 1,
        "TargetUnitId": 42,
        "DamageTypeName": "MGC",
        "IsCritical": True,
        "SkillId": 101,
        "Damage": 1234,
    }
    buff = {
        "SourceUnitId": 2,
        "TargetUnitId": 1,
        "IsBuff": True,
        "BuffParamKindName": "MAGIC_STR",
        "StartFrame": 130,
        "EndFrame": 175,
        "ActionId": 201,
    }
    spend = {
        "TargetUnitId": 1,
        "SkillId": 101,
        "Frame": 100,
        "SetEnergyTypeName": "BY_USE_SKILL",
        "IsReadyAfter": False,
    }
    response = {
        "BattleFrames": 350,
        "PlayerList": deepcopy(request["PlayerList"]),
        "EnemyList": [{"unitId": 42}],
        "Stats": {
            "UBTime": [[100.001, 300], [120, 150]],
            "HitTraceEvents": [hit, dict(hit, SkillId=102, Damage=10**8)],
            "BuffDebuffEvents": [
                buff,
                dict(buff, SourceUnitId=1, StartFrame=115),
                dict(buff, BuffParamKindName="ATK", StartFrame=108),
                dict(buff, IsBuff=False, StartFrame=117),
            ],
            "TpChangeEvents": [
                {"TargetUnitId": 1, "Frame": 70, "CrossedReady": True, "IsReadyAfter": True},
                {
                    "TargetUnitId": 1,
                    "Frame": 95,
                    "IsReadyBefore": True,
                    "IsReadyAfter": True,
                    "SkillId": 202,
                    "OverflowDelta": 76,
                    "SourceUnitId": 2,
                },
                spend,
            ],
        },
    }
    return request, response


class BurstPolishTests(unittest.TestCase):
    def test_match_spent_ub_and_hit_offset_with_correct_external_stats(self):
        baseline, trace = fixture()
        expected = deepcopy(baseline)
        moves = propose(baseline, trace, family="burst")
        self.assertEqual(len(moves), 1)
        new, why = moves[0]
        expected["UBExecTimeList"][0][0] = 121.001
        self.assertEqual(new, expected)
        self.assertEqual(why["target_hit"], 131)
        self.assertEqual(why["hit_damage"], 1234)
        self.assertEqual(why["active_events_proposed"], 1)
        self.assertEqual(baseline["UBExecTimeList"][0][0], 100.001)

    def test_overflow_before_manual_cast_requires_previous_ready_crossing(self):
        baseline, trace = fixture()
        options = propose(baseline, trace, family="tp")
        self.assertEqual({r["UBExecTimeList"][0][0] for r, _ in options}, {71.001, 94.001})
        self.assertEqual({e["overflow"] for _, e in options}, {76})
        trace["Stats"]["TpChangeEvents"].insert(
            1, {"TargetUnitId": 1, "Frame": 91, "IsReadyAfter": False}
        )
        self.assertFalse(propose(baseline, trace, family="tp"))

    def test_leave_ambiguous_gates_automatic_lanes_and_other_priorities_alone(self):
        baseline, trace = fixture()
        for field in ("IsAutoMode", "IsSetMode", "UseSequenceUB", "IsSemanMode", "EventControls"):
            self.assertFalse(propose(dict(baseline, **{field: True}), trace))
        self.assertFalse(propose(dict(baseline, SetToggles=[True, True]), trace))
        self.assertFalse(
            propose(dict(baseline, UBExecTimeList=[[99, 100.001, 300], [120, 150], [180]]), trace)
        )
        baseline["UBExecTimeList"][2] = [121]
        self.assertFalse(propose(baseline, trace, family="burst"))

    def test_fixed_damage_and_slip_do_not_match_an_attack_buff(self):
        request, trace = fixture()
        hits = trace["Stats"]["HitTraceEvents"]
        hits[0]["DamageTypeName"] = "FIXED"
        self.assertFalse(propose(request, trace, family="burst"))
        hits[0].update(DamageTypeName="MGC", IsSlipDamage=True)
        self.assertFalse(propose(request, trace, family="burst"))
