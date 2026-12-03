import copy
import unittest
from unittest.mock import patch

from mzq_search.duty_profiles import make_duty
from mzq_search.replay_checks import evaluate_replay_checks, validate_replay_checks


def unit(uid, skill_id, side="ally"):
    effect = dict(kind="TP", direction="up", target_side=side, base_magnitude=100, action_id=skill_id * 100 + 2)
    skill = dict(skill_id=skill_id, actions=[dict(action_type=36, action_id=skill_id * 100 + 1)],
                 effects=[effect])
    return dict(unit_id=uid, skills=[skill])


class DutyProfileTests(unittest.TestCase):
    def setUp(self):
        self.profiles = dict(schema=1, units={"10": unit(10, 100), "11": unit(11, 200),
                                               "12": unit(12, 300, "self")})
        alt = copy.deepcopy(self.profiles["units"]["11"]["skills"][0])
        alt["skill_id"] = 201
        self.profiles["units"]["11"]["skills"].append(alt)

    def test_compile_ready_uses_active_runtime_ids(self):
        duty = make_duty(self.profiles, "tp-ready", 10, 99)["duties"][0]
        self.assertEqual(duty["requires"], [10])
        p, = duty["providers"]
        self.assertEqual(p["unit"], 11)
        check = {"name": "ready", **p["check"]}
        log = dict(Frame=47, SkillId=201, TargetUnitId=10, SourceUnitId=11,
                   SetEnergyTypeName="BY_CHANGE_ENERGY", AppliedDelta=50, CrossedReady=True)
        for change, status in [({}, "pass"), ({"SkillId": 999}, "fail"), ({"SkillId": None}, "unknown")]:
            trace = {"Stats": {"TpChangeEvents": [{**log, **change}]}}
            self.assertEqual(evaluate_replay_checks(trace, {"checks": [check]})[0]["status"], status)
        with self.assertRaises(ValueError):
            make_duty(self.profiles, "tp-ready", 10, 99, providers=[12])

    def test_field_hits_are_bound_to_specific_actions_and_part(self):
        duty = make_duty(self.profiles, "field-hit", 90, 100, part=1, providers=[11])["duties"][0]
        self.assertEqual(duty["enemy_ids"], [90])
        check = {"name": "field", **duty["providers"][0]["check"]}
        row = dict(Frame=90, ActionId=20001, TargetUnitId=90, SourceUnitId=11, TargetPartsIndex=1)
        for diff, status in [({}, "pass"), ({"TargetPartsIndex": 2}, "fail"), ({"ActionId": 3001}, "fail")]:
            table = {"Stats": {"HitTraceEvents": [{**row, **diff}]}}
            self.assertEqual(evaluate_replay_checks(table, {"checks": [check]})[0]["status"], status)

    def test_refund_only_does_not_qualify_as_direct_charge(self):
        for skill in self.profiles["units"]["11"]["skills"]:
            skill["actions"].append(dict(action_type=133, detail=[20002, 0, 0]))
        with self.assertRaisesRegex(ValueError, "no eligible providers"):
            make_duty(self.profiles, "tp-ready", 10, 99)

    def test_substitute_ranking_only_sees_account_eligible_providers(self):
        self.profiles["units"]["13"] = unit(13, 400)
        role_cards = {"schema": 1, "units": {
            str(uid): {"unit_id": uid, "roles": {"ally_tp": []}} for uid in (10, 11, 12, 13, 14)
        }}
        with patch("mzq_search.duty_profiles.alternatives", return_value=[{"unit_id": 13}]) as rank:
            config = make_duty(self.profiles, "tp-ready", 10, 99, cards=role_cards, instead_of=11)
        self.assertEqual({u["unit_id"] for u in rank.call_args.kwargs["candidates"]}, {11, 13})
        self.assertEqual([p["unit"] for p in config["duties"][0]["providers"]], [11, 13])

    def test_require_survival_on_that_hit(self):
        event = dict(kind="hit", target_unit_id=11, action_ids=[4, 5], min_remaining_hp=1)
        spec = {"checks": [dict(name="takes hit and lives", event=event)]}
        hit = dict(Frame=42, ActionId=5, TargetUnitId=11)
        for value, expected in [(0,"fail"),(-1,"fail"),(1,"pass"),(None,"unknown")]:
            row = dict(hit, RemainingHp=value)
            self.assertEqual(evaluate_replay_checks({"Stats":{"HitTraceEvents":[row]}}, spec)[0]["status"], expected)
        for invalid in (dict(action_ids=[]), dict(action_id=2), dict(action_ids=[4,4]),
                        dict(skill_ids=[True]), dict(min_remaining_hp="1")):
            with self.assertRaises(ValueError):
                validate_replay_checks({"checks": [dict(name="bad", event=dict(event, **invalid))]})
