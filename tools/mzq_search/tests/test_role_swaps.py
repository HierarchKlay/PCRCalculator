from copy import deepcopy
import unittest

from mzq_search.role_swaps import critical_roles, guide_composition, guide_swaps


def skill(uid, kind, direction, side, *, count=1, area=1, nominal=100, duration=12, conditional=False):
    sid = uid * 10 + 1
    return dict(
        slot="main_skill_1",
        skill_id=sid,
        variant="base",
        conditional=conditional,
        effects=[
            dict(
                action_id=sid * 100 + 1,
                kind=kind,
                direction=direction,
                target_side=side,
                target_count=count,
                target_range=300,
                target_area=area,
                duration_seconds=duration,
                base_magnitude=nominal,
                magnitude_mode="flat",
            )
        ],
    )


def party(profiles):
    return {"units": {str(uid): {"unit_id": uid, "skills": skills} for uid, skills in profiles.items()}}


def catalog():
    return party(
        {
            1: [skill(1, "ATK", "down", "enemy", count=99, area=2)],
            2: [skill(2, "TP", "up", "ally")],
            6: [skill(6, "ATK", "down", "enemy", count=99, area=2)],
            7: [skill(7, "ATK", "down", "enemy")],
            8: [skill(8, "ATK", "up", "ally")],
            9: [skill(9, "ATK", "down", "enemy", nominal=25, duration=1, conditional=True)],
        }
    )


def buff(target, kind="ATK", end=200):
    return dict(
        SourceUnitId=1,
        TargetUnitId=target,
        StartFrame=20,
        EndFrame=end,
        SkillId=11,
        ActionId=1101,
        IsBuff=False,
        BuffParamKindName=kind,
        Value=-100,
    )


def trace():
    hit = dict(
        Frame=100, SourceUnitId=100, TargetUnitId=5, RemainingHp=-1, Damage=500, DamageTypeName="ATK"
    )
    tp = dict(
        Frame=90,
        SourceUnitId=2,
        TargetUnitId=1,
        SkillId=21,
        SetEnergyTypeName="BY_CHANGE_ENERGY",
        CrossedReady=True,
        AppliedDelta=25,
    )
    return dict(
        PlayerList=[dict(unitId=i) for i in (1, 2, 3, 4, 5)],
        EnemyList=[dict(unitId=100)],
        Stats=dict(
            HitTraceEvents=[
                hit,
                dict(hit, Frame=200, SourceUnitId=3, TargetUnitId=100, RemainingHp=500, Damage=5000),
            ],
            BuffDebuffEvents=[buff(100), buff(101), buff(102), buff(5), buff(100, "MAGIC_STR")],
            TpChangeEvents=[tp, dict(tp, SkillId=1), dict(tp, SetEnergyTypeName="BY_ATK")],
        ),
    )


class MechanismSwapTests(unittest.TestCase):
    def test_roles_use_real_coverage_and_tp_actions(self):
        r = trace()
        p = catalog()
        # Deliberately omit the unrelated cross-faction synthetic event when counting co-targets.
        r["Stats"]["BuffDebuffEvents"].pop(3)
        roles = critical_roles(r, p)
        direct = next(x for x in roles if x["reason"] == "protect-hit")
        self.assertEqual(
            (direct["source_id"], direct["skill_id"], direct["target_id"], direct["kind"]),
            (1, 11, 100, "ATK"),
        )
        self.assertEqual(direct["observed_target_ids"], [100, 101, 102])
        self.assertEqual(direct["donor_effect"]["target_count"], 99)
        self.assertEqual([x["skill_id"] for x in roles if x["reason"] == "skill-tp-ready"], [21])
        self.assertNotIn("MAGIC_STR", [x["kind"] for x in roles])
        for e in r["Stats"]["BuffDebuffEvents"]:
            e["EndFrame"] = 95
        roles = critical_roles(r, p)
        self.assertFalse(any(x["reason"] == "protect-hit" for x in roles))
        gap = next(x for x in roles if x["reason"] == "protection-expired")
        self.assertEqual(gap["frame"] - gap["event_end"], 5)

    def test_role_can_be_active_on_final_frame_but_unclosed_unknowns_are_not_expired(self):
        r = trace()
        r["BattleFrames"] = 100
        effect = dict(buff(100, end=-1), IsActiveAtBattleEnd=True)
        r["Stats"]["BuffDebuffEvents"] = [effect]

        def reasons():
            return {x["reason"] for x in critical_roles(r, catalog()) if x["kind"] == "ATK"}

        self.assertIn("protect-hit", reasons())
        effect["StartFrame"] = 100
        self.assertNotIn("protect-hit", reasons())
        effect["StartFrame"] = 20
        for flag in (False, None):
            effect["IsActiveAtBattleEnd"] = flag
            self.assertEqual(reasons(), set())

    def test_magic_burst_does_not_credit_physical_boosts_or_fixed_damage(self):
        r = trace()
        r["Stats"]["HitTraceEvents"] = [
            dict(
                Frame=400,
                SourceUnitId=3,
                TargetUnitId=100,
                RemainingHp=900,
                Damage=300,
                DamageTypeName="MGC",
            )
        ]
        r["Stats"]["BuffDebuffEvents"] = [
            dict(buff(3, kind, 500), IsBuff=True) for kind in ("ATK", "MAGIC_STR")
        ]
        p = catalog()
        kinds = [x["kind"] for x in critical_roles(r, p)]
        self.assertIn("MAGIC_STR", kinds)
        self.assertIn("DAMAGE_MAGIC", kinds)
        self.assertNotIn("ATK", kinds)
        r["Stats"]["HitTraceEvents"][0]["DamageTypeName"] = "NONE"
        self.assertFalse(any(x["reason"] == "support-burst" for x in critical_roles(r, p)))

    def test_swaps_require_matching_semantics_and_prefer_observed_target_geometry(self):
        p = catalog()
        root = (1, 2, 3, 4, 5)
        r = trace()
        r["Stats"]["BuffDebuffEvents"].pop(3)
        roles = critical_roles(r, p)
        candidates = [(2, 3, 4, 5, i) for i in [7, 8, 9, 6]]
        rows = guide_swaps([root], candidates, {root: roles}, p, 8)
        self.assertEqual([x["added"] for x in rows], [6, 7, 9])
        full, single, conditional = [x["matches"][0] for x in rows]
        self.assertEqual(full["candidate_effect"]["target_count"], 99)
        self.assertIn("fewer-targets-than-observed", single["warnings"])
        self.assertIn("weaker-nominal-effect", conditional["warnings"])
        self.assertIn("conditional-skill", conditional["warnings"])
        self.assertIn("cannot-cover-from-observed-start", conditional["warnings"])
        self.assertFalse(guide_swaps([root], candidates, {}, p, 4))
        self.assertFalse(guide_swaps([root], [(2, 3, 4, 8, 9)], {root: roles}, p, 4))

    def test_composition_rewards_matching_support_on_another_character(self):
        p = party(
            {
                1: [skill(1, "DAMAGE_PHYSICAL", "apply", "enemy")],
                3: [skill(3, "ATK", "up", "ally")],
                4: [skill(4, "DEF", "down", "enemy")],
                5: [skill(5, "HEAL", "up", "ally")],
                8: [skill(8, "MAGIC_STR", "up", "ally")],
                9: [skill(9, "ATK", "up", "self")],
            }
        )
        teams = [(1, 2, 4, 5, 8), (1, 2, 4, 5, 9), (1, 2, 3, 4, 5)]
        old = deepcopy(teams)
        result = guide_composition(teams, p, 3)
        self.assertEqual(result[0], teams[2])
        self.assertEqual(set(result), set(teams))
        self.assertEqual(teams, old)
