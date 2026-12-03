from copy import deepcopy
import unittest
from unittest.mock import patch

from mzq_search.demo_windows import demonstration_blocks, joint_demo_moves
from mzq_search.optimize import optimize
from mzq_search.search_sim import Simulations
from test_optimize import controller_result, template


class DemoWindowTests(unittest.TestCase):
    def setUp(self):
        self.q = template()
        self.q["BattleTime"] = 90
        self.ids = [p["unitId"] for p in self.q["PlayerList"]]
        self.frames = [[200, 1101, 4600] for _ in self.ids]
        self.q["UBExecTimeList"] = [[] for _ in range(5)] + [[2120.002]]
        self.result = dict(PlayerList=self.q["PlayerList"], BattleFrames=5399, Result=2,
                           Stats={"UBTime": self.frames})
        self.model = [{"source": "synthetic", "rows": {
            str(u): [1000 + i * 0.001, 1200 + i] for i, u in enumerate(self.ids)}}]

    def test_joint_splice_preserves_common_shift_prefix_suffix_and_enemy(self):
        original = deepcopy(self.q)
        idx = demonstration_blocks(self.model, self.ids[::-1], 5399)
        moves = joint_demo_moves(self.q, self.result, idx, generation=0, limit=20)
        self.assertEqual(self.q, original)
        rows = next(q["UBExecTimeList"] for label, q in moves if label.startswith("demo-window"))
        for i, lane in enumerate(rows[:5]):
            self.assertEqual(lane, [200, 1101 + i * .001, 1301 + i, 4600])
        self.assertEqual(rows[5], [2120.002])
        coalitions = [q["UBExecTimeList"] for label, q in moves if label.startswith("demo-team")]
        self.assertEqual({sum(r != old for r, old in zip(rs, self.frames)) for rs in coalitions}, {4,5})

    def test_inapplicable_data_and_incomplete_trace(self):
        uid = str(self.ids[0])
        self.assertEqual(demonstration_blocks([{"source": "x", "rows": {uid:[120]}}], self.ids, 100), [])
        blocks = demonstration_blocks(self.model, self.ids, 5399)
        self.result["BattleFrames"] = 1800
        self.assertEqual(joint_demo_moves(self.q, self.result, blocks, generation=1, limit=4), [])
        with self.assertRaisesRegex(ValueError, "expert_model"):
            optimize(self.q, "improve", Simulations("http://localhost", 80), joint_windows=True)

    def test_normal_improve_uses_operator_and_remains_within_budget(self):
        sim = Simulations("http://localhost", 100)
        with (
            patch("mzq_search.search_sim._run_batch", side_effect=lambda _, qs, __: [controller_result(q) for q in qs]),
            patch("mzq_search.optimize.joint_demo_moves", wraps=joint_demo_moves) as calls,
        ):
            report = optimize(self.q, "improve", sim, expert_model=self.model, joint_windows=True,
                              width=2, moves=9, rounds=2, confirm=1, holdout=2)
        self.assertTrue(calls.called)
        self.assertLessEqual(report["simulations"], sim.budget)
