from copy import deepcopy
import unittest

from mzq_search.action_completion import complete_actions
from mzq_search.survival import survival_starts, survival_metrics


PLAYERS = [{"unitId": i} for i in range(10, 15)]
REQUEST = {
    "PlayerList": PLAYERS,
    "BattleTime": 10,
    "UBExecTimeList": [[432.718], [], [], [], [], []],
    "EventControls": [[42]],
}


def hit(f, source=99, target=10, hp=300, damage=10, kind="ATK"):
    return dict(
        Frame=f,
        SourceUnitId=source,
        TargetUnitId=target,
        RemainingHp=hp,
        Damage=damage,
        DamageTypeName=kind,
    )


def result(hits, result=2, end=599, score=500):
    return {
        "PlayerList": PLAYERS,
        "Stats": {"HitTraceEvents": hits, "UBTime": [[44], [], [], [], []]},
        "Result": result,
        "OnceResult": {"currentDamage": score},
        "BattleFrames": end,
    }


class SurvivalTests(unittest.TestCase):
    def test_unclosed_support_needs_both_engine_markers(self):
        r = result([hit(599, source=10, target=99)])
        event = {
            "SourceUnitId": 11,
            "TargetUnitId": 10,
            "StartFrame": 200,
            "EndFrame": -1,
            "IsActiveAtBattleEnd": True,
            "IsBuff": True,
            "BuffParamKindName": "ATK",
        }
        r["Stats"]["BuffDebuffEvents"] = [event]
        self.assertEqual(survival_metrics(REQUEST, r)["covered_damage_share"], 1)
        event["IsActiveAtBattleEnd"] = False
        self.assertEqual(survival_metrics(REQUEST, r)["covered_damage_share"], 0)
        event.pop("EndFrame")
        event["IsActiveAtBattleEnd"] = True
        self.assertEqual(survival_metrics(REQUEST, r)["covered_damage_share"], 0)

    def test_individual_ko_revival_timeout_and_early_kill(self):
        hurt = survival_metrics(REQUEST, result([hit(588, hp=0), hit(590, hp=10)]))
        self.assertEqual(
            (hurt["completed"], hurt["first_ko_frame"], hurt["trace_living_at_finish"]), (True, 588, 5)
        )
        self.assertFalse(hurt["ko_free_finish"])
        self.assertEqual(hurt["observed_revivals"], {10: 590})
        self.assertIsNone(hurt["living_at_finish"])
        early = survival_metrics(REQUEST, result([hit(77, 10, 99, 0)], result=0, end=77))
        self.assertTrue(early["boss_killed"] and early["ko_free_finish"])
        wiped = survival_metrics(REQUEST, result([hit(44, hp=0)], result=1, end=44))
        self.assertFalse(wiped["completed"])
        unknown = result(None)
        self.assertIsNone(survival_metrics(REQUEST, unknown)["known_never_down"])
        self.assertFalse(survival_metrics(REQUEST, unknown)["ko_free_finish"])

    def test_coverage_matches_targets_damage_kind_and_window(self):
        r = result(
            [
                hit(9, 10, 99),
                hit(10, 10, 99),
                hit(20, 10, 99),
                hit(15, 10, 99, kind="MGC"),
                hit(15, 99, 10),
                hit(15, 99, 10, kind="MGC"),
            ]
        )

        def buff(kind, party, target, positive, act):
            return dict(
                SourceUnitId=party,
                TargetUnitId=target,
                BuffParamKindName=kind,
                IsBuff=positive,
                StartFrame=10,
                EndFrame=20,
                ActionId=act,
            )

        r["Stats"]["BuffDebuffEvents"] = [
            buff("ATK", 10, 10, True, 1),
            buff("DEF", 13, 99, False, 2),
            buff("ATK", 11, 99, False, 3),
        ]
        m = survival_metrics(REQUEST, r)
        self.assertEqual(m["covered_damage_share"], 0.25)
        self.assertEqual(m["multi_effect_damage_share"], 0.25)
        self.assertEqual(m["protection_hit_share"], 0.5)

    def test_phase_drops_existing_axis_respects_budget_and_keeps_both_extremes(self):
        class Engine:
            budget = 8
            used = 0

            def many(self, pairs, detailed=False):
                self.used += len(pairs)
                assert self.used <= self.budget and detailed
                out = []
                for q, seed in pairs:
                    assert (
                        q["UBExecTimeList"][0] != [432.718]
                        and not q.get("EventControls")
                        and seed == 373
                    )
                    if not any(q["SetToggles"]) and not q["IsAutoMode"]:
                        out.append(result([hit(100)], score=15))
                    else:
                        out.append(result([hit(590, hp=-2)], score=500))
                return out

        src = deepcopy(REQUEST)
        sim = Engine()
        axes, rep = survival_starts(src, sim, 373, 8)
        self.assertEqual(src, REQUEST)
        self.assertTrue(rep["selected"][0]["ko_free_finish"])
        self.assertTrue(any(m["damage"] == 500 and not m["ko_free_finish"] for m in rep["selected"]))
        self.assertEqual(axes[0][0], rep["selected"][0]["label"])
        self.assertEqual(rep["simulations"], sim.used)
        self.assertEqual(survival_starts(src, Engine(), 373, 0)[1]["status"], "insufficient-budget")

    def test_completion_restores_supported_regular_action_and_preserves_other_controllers(self):
        q = deepcopy(REQUEST)
        q["UBExecTimeList"] = [[] for _ in range(6)]
        q["SetToggles"] = [True] * 5
        r = result([hit(300, hp=-5)])
        s = r["Stats"]
        s["UBTime"] = [[200], [], [], [], []]
        s["SkillExecEvents"] = [
            dict(UnitId=10, SkillId=555, StartFrame=2, EndFrame=52),
            dict(UnitId=10, SkillId=555, StartFrame=200, EndFrame=200),
            dict(UnitId=10, SkillId=788, StartFrame=211, EndFrame=271),
        ]
        s["BuffDebuffEvents"] = [dict(SourceUnitId=10, TargetUnitId=11, SkillId=555, Value=10)]
        candidates = complete_actions(q, r)
        self.assertEqual(candidates[0][1]["UBExecTimeList"][0][0], 272)
        self.assertEqual(candidates[0][1]["SetToggles"], [False, True, True, True, True])
        s["BuffDebuffEvents"] = []
        self.assertEqual(complete_actions(q, r), [])
