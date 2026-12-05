import unittest

from mzq_search.carryover import simultaneous_finish


class SimultaneousFinishTest(unittest.TestCase):
    def test_d4_examples(self):
        for roll, expected in [(514517092, 90), (508807687, 87)]:
            result = simultaneous_finish(1660000000, [roll] * 4)
            self.assertEqual(result["carryover_seconds"], expected)

    def test_rounding_boundary_is_strict(self):
        at = simultaneous_finish(2910, [900, 900, 900, 900])
        above = simultaneous_finish(2910, [900, 900, 900, 901])
        self.assertEqual(at["minimum_closer_damage_for_full_carryover"], 901)
        self.assertEqual(at["carryover_seconds"], 89)
        self.assertEqual(above["carryover_seconds"], 90)

    def test_exact_kill_and_non_kills(self):
        self.assertEqual(simultaneous_finish(100, [70, 30])["carryover_seconds"], 20)
        self.assertEqual(simultaneous_finish(100, [50, 0])["status"], "boss_survives")
        self.assertEqual(simultaneous_finish(100, [100, 10])["status"], "already_defeated")
        self.assertIsNone(simultaneous_finish(100, [100, 10])["carryover_seconds"])

    def test_invalid_inputs(self):
        for hp, damage in [(0, [5, 5]), (100, [120]), (100, [1, -1]), (100, [1, 1.5])]:
            with self.subTest(hp=hp, damage=damage), self.assertRaises(ValueError):
                simultaneous_finish(hp, damage)
