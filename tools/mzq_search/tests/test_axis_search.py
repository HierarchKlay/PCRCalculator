import unittest
from copy import deepcopy

from mzq_search.axis_search import _active_rows, archive_key, initial_axes, neighbors


def replay():
    players = [{"unitId": i} for i in range(1, 6)]
    # Player 2's second skill is interrupted at 120. Its earlier full execution
    # delivered attack down after 20 frames. Delaying the UB to 141 covers the fatal 160.
    request = dict(
        PlayerList=players,
        BattleTime=10,
        IsSetMode=False,
        IsAutoMode=False,
        SetToggles=[False] * 5,
        UBExecTimeList=[[100], [120, 410], [], [], [], [99.001]],
    )
    stats = dict(
        UBTime=[[100], [120], [], [], []],
        SkillExecEvents=[
            dict(UnitId=2, SkillId=77, StartFrame=20, EndFrame=70),
            dict(UnitId=2, SkillId=77, StartFrame=120, EndFrame=120),
        ],
        BuffDebuffEvents=[
            dict(
                SourceUnitId=2,
                TargetUnitId=55,
                SkillId=77,
                IsBuff=False,
                BuffParamKindName="ATK",
                StartFrame=40,
                EndFrame=110,
            )
        ],
        HitTraceEvents=[dict(Frame=160, TargetUnitId=3, SourceUnitId=55, RemainingHp=-7)],
        TpChangeEvents=[dict(Frame=85, TargetUnitId=4, CrossedReady=True)],
    )
    return request, dict(PlayerList=deepcopy(players), Stats=stats, BattleFrames=200)


class TestTimelineSearch(unittest.TestCase):
    def test_fresh_seeds_ignore_incoming_controller_and_queue(self):
        request, _ = replay()
        other = deepcopy(request)
        other.update(
            UBExecTimeList=[[9888]] * 6,
            IsSemanMode=True,
            SemanUBSequenceData=[3],
            SemanUBExecTimeList=[[2]],
            EventControls=[{}],
        )
        self.assertEqual(initial_axes(request), initial_axes(other))
        self.assertEqual(initial_axes(request, 0), [])
        for _, example in initial_axes(request):
            self.assertEqual(example["UBExecTimeList"], [[]] * 6)

    def test_causal_move_preserves_future_and_boss_lane(self):
        request, response = replay()
        old = deepcopy(request)
        proposals = neighbors(request, response, limit=8)
        self.assertEqual(len(proposals), 8)
        self.assertTrue(proposals[0][0].startswith("cover-lethal-hit"))
        self.assertEqual(proposals[0][1]["UBExecTimeList"], [[100], [141, 410], [], [], [], [99.001]])
        self.assertEqual(request, old)
        self.assertEqual(archive_key(response)[:2], (3, 1))

    def test_auto_materializes_actual_ubs_and_preserves_queued_future(self):
        request, response = replay()
        request["IsAutoMode"] = True
        request["UBExecTimeList"][1] = [99, 410]
        q = neighbors(request, response, limit=1)[0][1]
        self.assertEqual(q["UBExecTimeList"][1], [141, 410])
        self.assertFalse(q["IsAutoMode"])
        self.assertFalse(any(q["SetToggles"]))

    def test_blank_axis_discovers_ready_cast(self):
        request, response = replay()
        request["UBExecTimeList"] = [[] for _ in range(6)]
        response["Stats"] = {
            "UBTime": [[] for _ in range(5)],
            "SkillReadyCrossingFrames": [[], [320], [], [], []],
        }
        result = neighbors(request, response)
        inserted = [q for name, q in result if name.startswith("insert-at-tp")]
        self.assertEqual(inserted[0]["UBExecTimeList"][1], [320])
        resumed = [q for name, q in result if name.startswith("resume-after-wipe")]
        self.assertGreater(len(resumed[0]["UBExecTimeList"][1]), 1)

    def test_frozen_lanes_follow_engine_order_without_changing_loadouts(self):
        request, response = replay()
        request["SetToggles"] = [True] * 5
        request["PlayerList"].reverse()
        request["PlayerList"][0]["level"] = 12
        q = neighbors(request, response, 1)[0][1]
        self.assertEqual([u["unitId"] for u in q["PlayerList"]], [1, 2, 3, 4, 5])
        self.assertEqual(q["PlayerList"][-1]["level"], 12)

    def test_queued_cast_after_individual_knockout_before_wipe_is_retained(self):
        request, response = replay()
        request["IsAutoMode"] = True
        request["UBExecTimeList"][2] = [170, 200, 300]
        # Lane 3 falls at frame 160; the rest of the party lasts to frame 200.
        self.assertEqual(_active_rows(request, response)[2], [170, 200, 300])
