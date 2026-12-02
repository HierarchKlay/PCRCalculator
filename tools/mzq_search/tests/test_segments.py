import unittest
from copy import deepcopy

from mzq_search.segments import segment_moves


def sample():
    players = [{"unitId": i, "level": 300 + i} for i in range(1, 6)]
    # The planned 410-frame cast is invisible in a battle ending at 180.
    request = dict(
        PlayerList=players,
        UBExecTimeList=[[100, 410], [100.001], [130], [], [], [222]],
        BattleTime=10,
        SetToggles=[False] * 5,
    )
    response = dict(
        PlayerList=players,
        BattleFrames=180,
        Stats=dict(
            UBTime=[[100], [100.001], [130], [], []],
            SkillReadyCrossingFrames=[[95], [], [144], [], []],
            HitTraceEvents=[{"Frame": 160, "TargetUnitId": 4, "RemainingHp": -5}],
        ),
    )
    return request, response


class SegmentTests(unittest.TestCase):
    def test_rigid_and_repaired_window_preserve_gates_and_suffix(self):
        q, r = sample()
        original = deepcopy(q)
        moves = segment_moves(q, r)
        kinds = {label.rsplit("-", 1)[0]: proposal for label, proposal in moves}
        self.assertEqual(set(kinds), {"shift-window", "repair-window"})
        shifted = kinds["shift-window"]["UBExecTimeList"]
        self.assertAlmostEqual(shifted[2][0] - shifted[0][0], 30)
        repaired = kinds["repair-window"]["UBExecTimeList"]
        self.assertEqual([repaired[0][0], repaired[2][0]], [95, 144])
        for _, candidate in moves:
            rows = candidate["UBExecTimeList"]
            self.assertAlmostEqual(rows[1][0] - rows[0][0], 0.001)
            self.assertEqual(rows[0][1], 410)
            self.assertEqual(rows[3:], [[], [], [222]])
            changed = sum(
                x != y for old, new in zip(original["UBExecTimeList"], rows) for x, y in zip(old, new)
            )
            self.assertGreaterEqual(changed, 2)
        self.assertEqual(q, original)
        self.assertEqual(segment_moves(q, r, limit=1), moves[:1])

    def test_auto_parent_uses_realized_frames_and_engine_player_order(self):
        q, r = sample()
        r["PlayerList"] = deepcopy(r["PlayerList"])
        q["PlayerList"].reverse()
        q["IsAutoMode"] = True
        q["UBExecTimeList"] = [[], [], [], [], [], [222]]
        result = segment_moves(q, r)[0][1]
        self.assertEqual(result["PlayerList"], r["PlayerList"])
        self.assertFalse(result["IsAutoMode"])
        self.assertEqual([len(a) for a in result["UBExecTimeList"]], [1, 1, 1, 0, 0, 1])

    def test_skip_single_and_enemy_shared_frame(self):
        q, r = sample()
        q["UBExecTimeList"][-1] = [100.002]
        self.assertEqual(segment_moves(q, r), [])
        q["UBExecTimeList"] = [[100], [], [], [], [], []]
        self.assertEqual(segment_moves(q, r), [])
