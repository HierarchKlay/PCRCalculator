import unittest

from mzq_search.tp_budget import compare_export_budgets, compare_replay_budgets


def event(frame, before, requested, after, target=9, kind="gain"):
    return {"Frame": frame, "TargetUnitId": target, "EnergyBefore": before, "EnergyAfter": after,
            "EnergyCap": 100, "DeltaBeforeCap": requested, "OverflowDelta": requested - (after - before),
            "AppliedDelta": after - before, "SetEnergyTypeName": kind, "CrossedReady": before < 100 <= after}


def trace(rows, casts=(), end=25, seed=22):
    return {"Success": True, "Result": 2, "CurrentSeed": seed, "BattleFrames": end,
            "PlayerList": [{"unitId": 9}, {"unitId": 4}], "EnemyList": [{"unitId": 200}],
            "Stats": {"TpChangeEvents": rows, "UBTime": [list(casts), [5]]}}


class TestTpBudget(unittest.TestCase):
    def test_saving_overflow_can_leave_receipts_and_casts_unchanged(self):
        def run(raw):
            return trace([event(1, 0, raw, 100), event(4, 100, -100, 0, kind="BY_USE_SKILL"),
                          event(6, 0, 40, 40), event(7, 0, 130, 100, target=4)], [4])
        report = compare_replay_budgets(run(125), run(110), 9)
        self.assertEqual(report["candidate_minus_baseline"],
                         dict(raw_positive=-15, positive_overflow=-15, applied_positive=0,
                              observed_ub_spend=0, casts_count=0, crossings_count=0))
        self.assertEqual(report["candidate"]["last_observed_tp_after"], 40)
        self.assertNotIn("reported_terminal_tp", report["candidate"])
        self.assertEqual(report["first_ordinal_crossing_change"], {"change": "unchanged"})

    def test_crossing_and_cast_can_change_independently_and_share_frame(self):
        a = trace([event(7, 0, 100, 100), event(7, 100, -100, 0, kind="BY_USE_SKILL")], [7.001])
        b = trace([event(6, 0, 110, 100), event(7, 100, -100, 0, kind="BY_USE_SKILL")], [7])
        report = compare_replay_budgets(a, b, 9)
        self.assertEqual(report["first_ordinal_crossing_change"]["change"], "earlier")
        self.assertEqual(report["first_ordinal_cast_change"]["change"], "same_frame_order")
        self.assertEqual(compare_replay_budgets(b, a, 9)["first_ordinal_crossing_change"]["change"], "later")

    def test_common_horizon_includes_fractional_cast_stamps_on_last_frame(self):
        a = trace([event(8, 0, 100, 100)], [8.002, 9], end=10)
        b = trace([event(7, 0, 100, 100)], [8.002], end=8)
        report = compare_replay_budgets(a, b, 9)
        self.assertEqual(report["baseline"]["casts"], [8.002])
        self.assertEqual(report["through_frame"], 8)
        with self.assertRaises(ValueError):
            compare_replay_budgets(a, b, 9, 9)

    def test_empty_channels_and_missing_unit_are_not_zero_tp(self):
        empty = trace([])
        empty["Stats"]["UBTime"] = [[], []]
        report = compare_replay_budgets(empty, empty, 9)
        self.assertNotIn("raw_positive", report["candidate"])
        self.assertIsNone(report["first_ordinal_crossing_change"])
        self.assertIsNone(report["first_ordinal_cast_change"])
        with self.assertRaises(ValueError):
            compare_replay_budgets(empty, empty, 8)

    def test_unpublished_tp_transition_is_flagged_and_mismatches_fail(self):
        a = trace([event(1, 0, 30, 30), event(1, 10, 40, 50)])
        self.assertEqual(compare_replay_budgets(a, a, 9)["baseline"]["tp_discontinuity_frames"], [1])
        with self.assertRaisesRegex(ValueError, "CurrentSeed"):
            compare_replay_budgets(a, trace([], seed=3), 9)
        del a["Stats"]["TpChangeEvents"][0]["DeltaBeforeCap"]
        with self.assertRaises(ValueError):
            compare_replay_budgets(a, a, 9)

    def test_compact_export_does_not_sum_selected_grants_as_all_income(self):
        def trial(ready, casts):
            return {"tp": [{"id": 9, "waste": 10, "end": 25, "ready": ready, "casts": casts,
                            "grants": [[2, 19, 50, 0]]}]}
        summary = {"a": trial([4], [7.001]), "b": trial([4, 20], [7.001])}
        report = compare_export_budgets(summary, "a", "b", 9)
        self.assertNotIn("applied_positive", report["candidate"])
        self.assertEqual(report["candidate_minus_baseline"]["casts_count"], 0)
        self.assertEqual(report["first_ordinal_crossing_change"],
                         {"ordinal": 2, "baseline": None, "candidate": 20, "change": "candidate_only"})

    def test_named_totals_export(self):
        table = {"runs": {"a": dict(income=145, lost=25, tp=10), "b": dict(income=125, lost=5, tp=10)}}
        kwargs = dict(root="runs", totals=["income", "lost", "tp"])
        report = compare_export_budgets(table, "a", "b", 9, **kwargs)
        self.assertEqual(report["candidate_minus_baseline"],
                         dict(raw_positive=-20, positive_overflow=-20, applied_positive=0, reported_terminal_tp=0))
        self.assertIsNone(report["first_ordinal_cast_change"])
        with self.assertRaises(ValueError):
            compare_export_budgets(table, "a", "b", 9, root="runs", totals=["tp", "lost", "income"])
