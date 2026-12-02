import sqlite3
import unittest

from mzq_search.mechanisms import decode_effect, read_skill, selected_slots


def action(typ, detail=0, values=(), **overrides):
    row = dict(action_type=typ, action_detail_1=detail, action_detail_2=0, action_detail_3=0,
               action_id=101, target_type=3, target_count=1, target_number=0,
               target_range=-1, target_assignment=1, target_area=1)
    for i in range(1, 8):
        row[f"action_value_{i}"] = values[i - 1] if i <= len(values) else 0
    return dict(row, **overrides)


class MechanismTests(unittest.TestCase):
    def test_equipment_slot_thresholds_rarity_and_special_levels(self):
        raw = dict(union_burst=1, union_burst_evolution=11, main_skill_1=2, main_skill_2=3,
                   main_skill_evolution_1=12, main_skill_evolution_2=13,
                   main_skill_revolution_1=22, sp_skill_1=31, sp_skill_evolution_1=32,
                   ex_skill_1=4, ex_skill_evolution_1=14)
        loadout = dict(level=361, skillLevel=[101, 102, 103, 104], rank=39,
                       rarity=5, uniqueEqLv=0, uniqueEq2Lv=0)
        selected = selected_slots(raw, loadout)
        self.assertEqual([c[2] for c in selected], [1, 2, 13, 31, 14])
        self.assertEqual(selected[3][3:], (361, "base", True))
        selected = selected_slots(raw, dict(loadout, rarity=6, uniqueEqLv=1, uniqueEq2Lv=-1))
        self.assertEqual([c[2] for c in selected], [11, 12, 3, 32, 14])
        selected = selected_slots(raw, dict(loadout, rarity=4, uniqueEqPlus=True, uniqueEq2Lv=-1))
        self.assertEqual([c[2] for c in selected], [1, 22, 3, 31, 4])
        selected = selected_slots(raw, dict(loadout, rarity=4, rank=1, uniqueEq2Lv=-1))
        self.assertEqual([c[2] for c in selected], [1, 31])

    def test_exact_effect_sign_and_nominal_strength(self):
        medusa = action(10, 11, [1, 18, 18, 12, 0], target_count=99)
        effect = decode_effect(medusa, 361)
        self.assertEqual((effect["kind"], effect["direction"], effect["target_side"]),
                         ("ATK", "down", "enemy"))
        self.assertEqual((effect["base_magnitude"], effect["duration_seconds"]), (6516, 12))
        vulnerability = decode_effect(action(10, 141, [1, 6, 0, 12]), 100)
        self.assertEqual((vulnerability["kind"], vulnerability["direction"]),
                         ("RECEIVE_CRITICAL_DAMAGE_RATE", "down"))
        self_buff = decode_effect(action(10, 10, [1, 15, 15, 12],
                                         target_type=7, target_assignment=2), 361)
        self.assertEqual(self_buff["target_side"], "self")
        self.assertEqual(decode_effect(action(90, 2, [1, 240, 15]), 361)["kind"], "BASE_ATK")
        self.assertIsNone(decode_effect(action(10, 999), 361))
        self.assertIsNone(decode_effect(action(28, 1), 361))
        self.assertEqual(decode_effect(action(46, 1, [10, 0, 444444]), 361)["damage_cap"], 444444)
        locked = decode_effect(action(13, 1, [1.6, 0, 100], target_assignment=2, target_type=7), 361)
        self.assertEqual((locked["kind"], locked["target_side"]), ("CONTROL_UB_SILENCE", "self"))

    def test_recipient_of_centered_field_and_distinct_control_subtypes(self):
        field = action(38, 10, [20, 1, 8, 0.5, 360], target_assignment=2, target_type=7,
                       action_detail_2=1)
        parsed = decode_effect(field, 10)
        self.assertEqual((parsed["target_side"], parsed["duration_seconds"], parsed["field_radius"]),
                         ("ally", 13, 360))
        heal = decode_effect(action(37, 3, [0.5, 0.5, 0.05, 0, 18.5, 0, 360],
                                    target_assignment=2, target_type=7), 361)
        self.assertEqual((heal["target_side"], heal["repeat"], heal["field_radius"]), ("ally", True, 360))
        self.assertEqual(decode_effect(action(8, 5), 1)["kind"], "CONTROL_BIND")
        self.assertEqual(decode_effect(action(8, 8), 1)["kind"], "CONTROL_PETRIFY")
        self.assertIsNone(decode_effect(action(1, 2, [45, 45, 3.6], description="与单体造成物理伤害"), 1))

    def test_rf_selects_highest_reached_threshold_and_keeps_runtime_id(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE unit_skill_data_rf(skill_id, min_lv, max_lv, rf_skill_id);
            INSERT INTO unit_skill_data_rf VALUES (3, 101, 199, 31), (3, 301, -1, 32);
            CREATE TABLE skill_data(skill_id, name, description, skill_cast_time, skill_area_width, action_1);
            INSERT INTO skill_data VALUES (3,'base','',1,0,0),(31,'first','',1,0,0),(32,'last','',1,0,0);
        """)
        for level, expected in ((100, 3), (101, 31), (250, 31), (301, 32)):
            row = read_skill(conn, conn, "main_skill_2", "main_skill_evolution_2", 3, level, "ue2", False, conn)
            self.assertEqual((row["skill_id"], row["data_skill_id"]), (3, expected))

    def test_search_filters_limits_and_preserves_evidence(self):
        from mzq_search.mechanisms import query_profiles
        debuff = decode_effect(action(10, 11, [1, 18, 18, 12], target_count=99), 361)
        field = dict(debuff, field_radius=400, action_id=102)
        raw = [dict(action_id=101), dict(action_id=102), dict(action_id=103)]
        skill = dict(slot="main_skill_1", variant="ue1", skill_id=10, data_skill_id=10,
                     name="whip", description="scale with stacks", conditional=False, actions=raw,
                     effects=[dict(debuff, modifier_action_ids=[103]), field])
        catalog = dict(schema=1, units={"1": dict(unit_id=1, name="player", skills=[skill])})
        [row] = query_profiles(catalog, "atk", "down", "enemy", 2, 12)
        self.assertEqual([a["action_id"] for a in row["related_actions"]], [101, 103])
        self.assertEqual(row["variant"], "ue1")
        self.assertFalse(list(query_profiles(catalog, "ATK", "up")))
        self.assertFalse(list(query_profiles(catalog, "ATK", min_duration=13)))
        with self.assertRaises(ValueError):
            list(query_profiles(catalog, "ATK", min_targets=0))
