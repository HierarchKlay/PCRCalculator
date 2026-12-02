import unittest
from copy import deepcopy

from mzq_search.burst_polish import burst_hit_audit, propose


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

    def test_audits_actual_packet_when_projection_adds_a_window_but_ub_damage_falls(self):
        request, before = fixture()
        why = propose(request, before, family="burst")[0][1]
        stats = before["Stats"]
        buff = stats["BuffDebuffEvents"][0]
        # One old cast expires as a new layer from the same action starts.
        stats["BuffDebuffEvents"].append(dict(buff, StartFrame=90, EndFrame=121, Value=10))
        after = deepcopy(before)
        stats2 = after["Stats"]
        stats2["UBTime"][0][0] = 121.001
        stats2["TpChangeEvents"][-1]["Frame"] = 121
        stats2["HitTraceEvents"][0].update(Frame=131, Damage=1200)
        hit = stats2["HitTraceEvents"][0]
        stats2["HitTraceEvents"].extend(
            [
                dict(hit, TargetUnitId=43),
                dict(hit, SourceUnitId=2),
                dict(hit, IsSlipDamage=True),
                dict(hit, Frame=300),
            ]
        )
        match = burst_hit_audit(before, after, why)
        self.assertEqual(match["direct_boss_damage_delta"], -34)
        old, new = (match[k]["packets"][0] for k in ("baseline", "selected"))
        self.assertEqual(old["proposed_action_records"], [{"start": 90, "end": 121, "value": 10}])
        self.assertEqual(new["proposed_action_records"], [{"start": 130, "end": 175, "value": None}])
        self.assertEqual(match["selected"]["critical_hits"], 1)
        self.assertEqual(
            match["baseline_trace_at_projected_frame"][0]["proposed_action_records"],
            new["proposed_action_records"],
        )
        self.assertEqual(match["selected"]["actor_casts"], [121.001, 300])

    def test_audit_distinguishes_missing_cast_or_logs_from_zero_positive_boss_damage(self):
        request, trace = fixture()
        why = propose(request, trace, family="burst")[0][1]
        changed = deepcopy(trace)
        changed["Stats"]["BuffDebuffEvents"] = None
        missing = burst_hit_audit(trace, changed, why)["selected"]["packets"][0]
        self.assertIsNone(missing["matching_record_count"])
        self.assertIsNone(missing["proposed_action_records"])
        changed["Stats"]["HitTraceEvents"] = []
        self.assertEqual(burst_hit_audit(trace, changed, why)["direct_boss_damage_delta"], -1234)
        changed["Stats"]["HitTraceEvents"] = None
        self.assertIsNone(burst_hit_audit(trace, changed, why)["direct_boss_damage_delta"])
        changed["Stats"]["UBTime"][0] = []
        self.assertEqual(burst_hit_audit(trace, changed, why)["selected"]["status"], "cast-missing")
        self.assertIsNone(burst_hit_audit(trace, trace, {"family": "tp"}))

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

    def test_live_at_battle_end_counts_through_last_frame_and_supplies_an_opening(self):
        request, trace = fixture()
        stats = trace["Stats"]
        buff = stats["BuffDebuffEvents"][0]
        buff.update(EndFrame=-1, IsActiveAtBattleEnd=True)
        why = propose(request, trace, family="burst")[0][1]
        self.assertEqual(why["window"], [130, -1])
        self.assertEqual(why["active_through_battle_frame"], 350)
        # Last cast in this lane, hitting on the very last observed battle frame.
        final = deepcopy(trace)
        final["Stats"]["UBTime"][0] = [121.001]
        final["Stats"]["TpChangeEvents"][-1]["Frame"] = 121
        final["Stats"]["HitTraceEvents"][0]["Frame"] = 350
        audit = burst_hit_audit(trace, final, why)
        packet = audit["selected"]["packets"][0]
        self.assertEqual(
            (packet["matching_record_count"], packet["proposed_action_records"][0]["end"]), (1, -1)
        )
        for flag in (False, None):
            buff["IsActiveAtBattleEnd"] = flag
            self.assertEqual(propose(request, trace, family="burst"), [])
        buff.pop("EndFrame")
        buff["IsActiveAtBattleEnd"] = True
        self.assertEqual(propose(request, trace, family="burst"), [])

    def test_fixed_damage_and_slip_do_not_match_an_attack_buff(self):
        request, trace = fixture()
        hits = trace["Stats"]["HitTraceEvents"]
        hits[0]["DamageTypeName"] = "FIXED"
        self.assertFalse(propose(request, trace, family="burst"))
        hits[0].update(DamageTypeName="MGC", IsSlipDamage=True)
        self.assertFalse(propose(request, trace, family="burst"))
