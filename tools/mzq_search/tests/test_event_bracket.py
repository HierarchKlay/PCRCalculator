import copy
import unittest
from mzq_search.event_bracket import bracket


class EventBracketTest(unittest.TestCase):
    def setUp(self):
        self.request = {"PlayerList": [{"unitId": 12}, {"unitId": 21}],
                        "UBExecTimeList": [[20, 45.001, 80], [30, 45]], "BattleTime": 2}

    def test_lag_and_fractional_order(self):
        before = copy.deepcopy(self.request)
        stage, arms, candidates = bracket(self.request, 12, 2, 45, 50, 64)
        self.assertEqual(stage["offsets"], [13, 15])
        self.assertEqual([a["request_time"] for a in arms.values()], [58.001, 60.001])
        self.assertEqual(candidates["shift+13"].request["UBExecTimeList"][1], [30, 45])
        self.assertEqual(before, self.request)

    def test_one_arm_can_be_control(self):
        _, arms, _ = bracket(self.request, 12, 2, 45, 49, 50)
        self.assertEqual(arms["before"]["candidate"], "baseline")

    def test_collision_and_crossing_not_silently_skipped(self):
        self.request["UBExecTimeList"][1].append(58.001)
        with self.assertRaisesRegex(ValueError, "before arm"):
            bracket(self.request, 12, 2, 45, 50, 64)
        with self.assertRaisesRegex(ValueError, "arm"):
            bracket(self.request, 12, 2, 45, 50, 90)

    def test_reject_unmatched_cast_and_mixed_input(self):
        for row in ((21, 7, 4, 6, 8), (12, 2, 47, 55, 60), (12, 2, 45, 50, 119)):
            with self.subTest(row=row), self.assertRaises(ValueError):
                bracket(self.request, *row)
        self.request["IsSetMode"] = True
        with self.assertRaises(ValueError):
            bracket(self.request, 12, 2, 45, 45, 65)
