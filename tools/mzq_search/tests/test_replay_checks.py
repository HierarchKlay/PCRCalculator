import unittest
from copy import deepcopy

from mzq_search.replay_checks import evaluate_replay_checks, validate_replay_checks


def check(trace, event, **options):
    spec = {"checks": [dict(name="claim", event=event, **options)]}
    return evaluate_replay_checks(trace, spec)[0]


def damage(frame, part=0):
    return dict(Frame=frame, SourceUnitId=10, TargetUnitId=50, SkillId=44,
                ActionId=441, TargetPartsIndex=part)


def charge(frame, **fields):
    row = dict(Frame=frame, SourceUnitId=20, TargetUnitId=10, SkillId=55,
               SetEnergyTypeName="BY_SKILL", AppliedDelta=100, CrossedReady=True)
    row.update(fields)
    return row


HIT = dict(kind="hit", source_unit_id=10, target_unit_id=50, skill_id=44, action_id=441, part=1)
TP = dict(kind="tp", source_unit_id=20, target_unit_id=10, min_applied=100, crossed_ready=True)


class ReplayChecksTests(unittest.TestCase):
    def test_part_action_and_closed_window_count_damage_instances(self):
        stats = dict(HitTraceEvents=[damage(5, 1), damage(6), damage(6, 1), damage(6, 1),
                                     dict(damage(6, 1), ActionId=442), damage(7, 1)])
        result = check(dict(Stats=stats), HIT, from_frame=5, by_frame=6, min_count=3)
        self.assertEqual((result["status"], result["frames"]), ("pass", [5, 6, 6]))
        self.assertTrue(result["count_exact"])
        self.assertEqual(check(dict(Stats=stats), HIT, by_frame=4)["status"], "fail")

    def test_tp_requires_post_cap_delta_crossing_and_right_parties(self):
        stats = dict(TpChangeEvents=[
            charge(3, SourceUnitId=30), charge(3, TargetUnitId=30), charge(3, CrossedReady=False),
            charge(4, DeltaBeforeCap=500, AppliedDelta=99.5), charge(5),
        ])
        result = check(dict(Stats=stats), TP)
        self.assertEqual((result["status"], result["count"], result["frames"]), ("pass", 1, [5]))
        stats["TpChangeEvents"] = [charge(2, SetEnergyTypeName="BY_USE_SKILL", AppliedDelta=-1000)]
        self.assertEqual(check(dict(Stats=stats), dict(kind="tp", tp_type="BY_USE_SKILL"))["status"], "pass")

    def test_instrumentation_and_recipient_scope(self):
        for trace in [{}, {"Stats": {}}, {"Stats": {"HitTraceEvents": None}},
                      {"Stats": {"HitTraceEvents": []}},
                      {"Success": False, "Stats": {"HitTraceEvents": [damage(4, 1)]}}]:
            with self.subTest(trace=trace):
                result = check(trace, HIT)
                self.assertEqual((result["status"], result["count"]), ("unknown", None))
        trace = {"PlayerList": [{"unitId": 11}], "Stats": {"TpChangeEvents": [charge(8)]}}
        self.assertEqual(check(trace, TP)["reason"], "tp_recipient_outside_player_trace")

    def test_anchor_strictness_and_same_frame_ambiguity(self):
        trace = {"Stats": {"HitTraceEvents": [damage(6, 1), damage(7, 1), damage(8, 1)],
                           "TpChangeEvents": [charge(7), charge(9)]}}
        result = check(trace, HIT, before_event=TP, min_count=2)
        self.assertEqual((result["status"], result["count_exact"], result["count"], result["anchor_frame"]),
                         ("unknown", False, 1, 7))
        self.assertEqual(result["reason"], "same_frame_cross_table_order")
        self.assertEqual(check(trace, HIT, before_event=TP)["status"], "pass")
        self.assertEqual(check(trace, HIT, before_event=TP, min_count=3)["status"], "fail")
        self.assertEqual(check(trace, HIT, before_event=TP, by_frame=6)["reason"], "anchor_absent")
        del trace["Stats"]["TpChangeEvents"]
        self.assertEqual(check(trace, HIT, before_event=TP)["status"], "unknown")

    def test_within_table_uses_append_order(self):
        trace = {"Stats": {"TpChangeEvents": [charge(5), charge(5, SetEnergyTypeName="BY_USE_SKILL"),
                                             charge(5)]}}
        anchor = dict(kind="tp", tp_type="BY_USE_SKILL")
        result = check(trace, dict(kind="tp", tp_type="BY_SKILL"), before_event=anchor, by_frame=5)
        self.assertEqual((result["status"], result["frames"], result["count_exact"]), ("pass", [5], True))

    def test_invalid_and_aggregate_results_cannot_prove_a_check(self):
        stats = {"HitTraceEvents": [damage(4, 1)]}
        for metadata in ({"Success": False}, {"CurrentSeedList": [17, 29]}, {"ResultList": [2]},
                         {"BattleFramesList": [5399, 5399]}, {"Validation": {"Checked": True, "Ok": False}}):
            with self.subTest(metadata=metadata):
                trace = dict(Stats=stats, **metadata)
                self.assertEqual(check(trace, HIT)["status"], "unknown")
        trace = dict(Stats=stats, Validation={"Checked": False, "Ok": False}, BattleFrames=10)
        self.assertEqual(check(trace, HIT, by_frame=5399, min_count=2)["status"], "fail")

    def test_incomplete_rows_do_not_create_false_negative_or_erase_proof(self):
        bad = damage(4, 1)
        del bad["ActionId"]
        trace = {"Stats": {"HitTraceEvents": [bad, damage(4, 1), dict(bad, TargetUnitId=500)]}}
        self.assertEqual(check(trace, HIT, min_count=2)["status"], "unknown")
        self.assertEqual(check(trace, HIT)["status"], "pass")
        self.assertEqual(check(trace, HIT, min_count=3)["status"], "fail")
        self.assertEqual(check(trace, HIT, by_frame=3)["count_exact"], True)

    def test_single_spec_reusable_and_deterministic_across_replays(self):
        spec = {"checks": [{"name": "land", "event": HIT}, {"name": "charge", "event": TP}]}
        before = deepcopy(spec)
        a = evaluate_replay_checks({"Stats": {"HitTraceEvents": [damage(4, 1)]}}, spec)
        b = evaluate_replay_checks({"Stats": {"HitTraceEvents": [damage(4)]}}, spec)
        self.assertEqual([r["status"] for r in a], ["pass", "unknown"])
        self.assertEqual([r["status"] for r in b], ["fail", "unknown"])
        self.assertEqual(spec, before)

    def test_bad_specs_rejected(self):
        valid = dict(name="a", event=HIT)
        invalid_specs = [{}, {"checks": []}, {"checks": [valid, valid]}] + [
            {"checks": [dict(valid, **changes)]} for changes in (
                {"by_frame": -1}, {"from_frame": 10, "by_frame": 5}, {"min_count": True},
                {"min_count": 0}, {"name": " "}, {"before_event": None}, {"frame_end": 9},
                {"event": dict(HIT, part=-2)}, {"event": dict(HIT, part=False)},
                {"event": dict(TP, action_id=0)}, {"event": dict(TP, min_applied=float("nan"))},
                {"event": dict(TP, crossed_ready=1)}, {"event": {"kind": []}},
            )
        ]
        for spec in invalid_specs:
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                validate_replay_checks(spec)
        with self.assertRaises(ValueError):
            evaluate_replay_checks([], {"checks": [valid]})
