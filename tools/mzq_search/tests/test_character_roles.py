import unittest

from mzq_search.character_roles import alternatives, build_catalog, character_card


def action(aid, typ, d1=1, d2=0, side=2, selector=3, count=1, magnitude=50, parent=0):
    raw = {"action_id": aid, "action_type": typ, "action_detail_1": d1, "action_detail_2": d2,
           "action_detail_3": 0, "description": "", "target_type": selector, "target_count": count,
           "target_number": 1, "target_assignment": side, "target_area": 3, "target_range": 2160}
    raw.update({f"action_value_{i}": magnitude if i == 1 else 0 for i in range(1, 8)})
    return {"action_id": aid, "depend_action": parent, "action": raw}


def skill(sid, slot, *actions):
    return {"skill_id": sid, "slot": slot, "skill": {"skill_id": sid, "name": str(sid)}, "actions": list(actions)}


def unit(uid, *skills):
    return {"unit_id": uid, "name": f"unit{uid}", "skills": list(skills)}


class CharacterRolesTest(unittest.TestCase):
    def test_single_action_dominance_requires_matching_target_and_duty(self):
        inv = [unit(uid, skill(uid * 10, "main_skill_1", action(uid, 16, selector=target, magnitude=m)))
               for uid, m, target in [(1, 40, 3), (2, 50, 3), (3, 70, 4), (4, 90, 7)]]
        c = build_catalog(inv, 300)
        best = alternatives(c, 1, "ally_tp")
        self.assertEqual([(r["unit_id"], r["relation"]) for r in best],
                         [(2, "限定单次面板优势"), (3, "同职线索")])
        self.assertNotEqual(alternatives(c, 2, "ally_tp")[0]["relation"], "限定单次面板优势")
        self.assertIn("self_tp", c["units"]["4"]["roles"])

    def test_guard_and_ub_trigger_keep_separate_receipts(self):
        direct = skill(100, "main_skill_1", action(1, 16))
        gated = skill(200, "main_skill_1", action(21, 23, d2=22),
                      action(22, 16, magnitude=110, parent=21))
        refund = skill(300, "union_burst", action(31, 133, d1=32), action(32, 16, d2=-1))
        c = build_catalog([unit(1, direct), unit(2, gated), unit(3, refund)], 360)
        g = c["units"]["2"]["roles"]["ally_tp"][0]
        self.assertIn(21, g["gate_ids"])
        self.assertFalse(g["simple_fixed"])
        self.assertEqual(set(c["units"]["3"]["roles"]), {"ally_ub_refund"})
        self.assertEqual(alternatives(c, 1, "ally_tp")[0]["relation"], "同职线索")

    def test_field_center_and_protection_direction(self):
        card = character_card(unit(1, skill(100, "union_burst_evolution",
              action(1, 36, d1=5, selector=7), action(2, 124),
              action(3, 106), action(4, 16, side=1, d1=2))), 300)
        self.assertIn("delegate_cover", card["roles"])
        self.assertIn("cover", card["roles"])
        field, = card["roles"]["attack_field"]
        self.assertEqual(field["slot"], "union_burst_evolution")
        self.assertEqual((field["target"]["side"], field["target"]["selector_label"]), ("enemy", "自身"))
        self.assertIn("enemy_tp_drain", card["roles"])

    def test_unmatched_unit_and_sp_variant_keep_identity(self):
        c = build_catalog([unit(1, skill(10, "sp_skill_1", action(1, 16))), unit(2)], 300)
        e, = c["units"]["1"]["roles"]["ally_tp"]
        self.assertIn("SP形态或循环", e["guard_kinds"])
        self.assertEqual(c["units"]["2"]["roles"], {})
        with self.assertRaisesRegex(ValueError, "duplicate"):
            build_catalog([unit(2), unit(2)], 300)

    def test_effective_rf_uses_new_values_and_preserves_runtime_id(self):
        base = skill(10, "main_skill_1", action(1, 16, magnitude=77))
        rf = skill(20, "main_skill_1", action(9, 16, magnitude=50))
        rf.update(skill_id=10, min_lv=301, max_lv=-1, rf_skill_id=20)
        base["rf_variants"] = [rf]
        u = unit(1, base)
        u["patterns"] = [{"pattern_id": 5, "loop_start": 2, "loop_end": 4,
                          "atk_pattern_1": 1001, "atk_pattern_2": 1, "atk_pattern_3": 1002, "atk_pattern_4": 1}]
        old = character_card(u, 300)["roles"]["ally_tp"][0]
        current = character_card(u, 301)["roles"]["ally_tp"][0]
        self.assertEqual(old["nominal"]["base_magnitude"], 77)
        self.assertEqual((current["skill_id"], current["data_skill_id"], current["action_id"]), (10, 20, 9))
        self.assertEqual(current["nominal"]["base_magnitude"], 50)
        self.assertEqual(current["cycles"][0], {"pattern_id": 5, "opening": [1], "loop": [], "loop_length": 3})

    def test_delegated_taunt_is_not_self_tanking(self):
        c = character_card(unit(1, skill(10, "union_burst", action(1, 20, selector=34),
                         action(2, 999))), 300)
        self.assertEqual(set(c["roles"]), {"delegate_taunt"})
        self.assertEqual(c["coverage"]["action_slots_with_duty"], 1)
        self.assertEqual(c["coverage"]["remaining_action_types"], {"999": 1})
