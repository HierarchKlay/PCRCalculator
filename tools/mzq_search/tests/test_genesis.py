import unittest
from copy import deepcopy

from mzq_search.genesis import _enemy_pauses, _with_gates, genesis_moves


class TestGenesis(unittest.TestCase):
    def setUp(self):
        self.players = [{"unitId": i} for i in range(10, 15)]
        self.request = dict(
            PlayerList=self.players,
            BattleTime=10,
            IsSetMode=False,
            SetToggles=[True, True, True, True, True],
            UBExecTimeList=[[]] * 6,
        )
        self.rows = [[60, 160], [80, 190], [], [], [], [17]]
        self.result = {
            "PlayerList": self.players,
            "BattleFrames": 400,
            "Stats": {"UBTime": self.rows[:5]},
        }

    def test_other_set_lanes_remain_live(self):
        q = _with_gates(self.request, self.result, list(range(10, 15)), self.rows, [(0, 1, 180)], 600)
        self.assertEqual(q["SetToggles"], [False, True, True, True, True])
        self.assertEqual(q["UBExecTimeList"][0][:3], [60, 180, 181])
        self.assertTrue(all(f == 181 for f in q["UBExecTimeList"][0][2:]))
        self.assertEqual(q["UBExecTimeList"][5], [17])

    def test_first_moves_from_own_replay_and_inputs_unchanged(self):
        old = deepcopy(self.request)
        moves = genesis_moves(self.request, self.result, limit=12)
        self.assertEqual(len(moves), 12)
        self.assertEqual(old, self.request)
        self.assertTrue(any(name.startswith("reactive-sync") for name, q in moves))
        self.assertTrue(all(all(t == sorted(t) for t in q["UBExecTimeList"]) for name, q in moves))

    def test_support_lull_requires_repeated_buff_of_attacker(self):
        stats = {
            "BuffDebuffEvents": [
                dict(IsBuff=True, SourceUnitId=300, TargetUnitId=500, StartFrame=f)
                for f in (10, 20, 30, 80, 90)
            ]
        }
        self.assertEqual(
            _enemy_pauses(stats, set(range(5)), {"Frame": 85, "SourceUnitId": 500}), [(30, 80)]
        )
