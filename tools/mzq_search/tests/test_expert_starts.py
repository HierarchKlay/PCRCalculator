from argparse import ArgumentParser
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mzq_search.expert_starts import _candidates, _nearest, expert_starts
from mzq_search.optimize import fingerprint, optimize
from mzq_search.search_cli import add_parser, run
from mzq_search.search_sim import Simulations
from test_optimize import POOL, controller_result, template


def demo():
    return [{"source": "example", "rows": {"5": [320, 520], "11": [], "12": [], "13": [], "14": [600]}}]


class ExpertStartsTests(unittest.TestCase):
    def test_model_validated_before_submitting_a_battle(self):
        invalid = [[], {}, [None], [{"source": "missing", "rows": {"1": [1]}}], demo() * 2]
        for value in ([-1], [float("nan")], [4, 1], [True], ["120"], None):
            records = demo()
            records[0]["rows"]["5"] = value
            invalid.append(records)
        for model in invalid:
            with self.subTest(model=model), patch("mzq_search.search_sim._run_batch") as transport:
                with self.assertRaisesRegex(ValueError, "expert model"):
                    optimize(
                        template(), "construct", Simulations("http://localhost", 200), expert_model=model
                    )
                transport.assert_not_called()

    def test_inapplicable_scenarios_rejected(self):
        opts = {"pool": POOL}
        for mode, kwargs in [
            ("pool", opts),
            ("neighbors", opts),
            ("improve", {}),
            ("construct", {"survival_starts": False}),
        ]:
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "expert_model"):
                optimize(
                    template(), mode, Simulations("http://localhost", 400), expert_model=demo(), **kwargs
                )

    def test_transferred_prefix_binds_to_actor_and_uses_target_set_when_blended(self):
        q = template()
        q.pop("BattleTime")
        original = deepcopy(q)
        r = {"PlayerList": q["PlayerList"], "Stats": {"UBTime": [[300, 480], [], [], [], []]}}
        teachers = _nearest(demo(), [5, 4, 3, 2, 1])
        candidates = dict(_candidates(q, r, teachers, 20))
        exact = candidates["demo-composite-k1-mix1"]
        self.assertEqual(exact["SetToggles"], [False, True, True, True, True])
        self.assertEqual(exact["UBExecTimeList"][0], [320] + [321] * 64)
        self.assertEqual(candidates["demo-composite-k3-mix0.5"]["UBExecTimeList"][0][:2], [310, 500])
        self.assertFalse(any(exact["UBExecTimeList"][1:]))
        self.assertEqual(q, original)
        self.assertEqual(len(candidates), len({fingerprint(s) for s in candidates.values()}))

    def test_no_matching_units_delegates_with_original_budget(self):
        q = template()
        q["PlayerList"] = [{"unitId": u} for u in range(60, 65)]
        sim = Simulations("http://localhost", 100)
        with patch("mzq_search.expert_starts.survival_starts", return_value=([], {})) as ordinary:
            self.assertEqual(expert_starts(q, sim, 63, 37, demo(), limit=3), ([], {}))
            ordinary.assert_called_once_with(q, sim, 63, 37, limit=3, preserve_actions=False)

    def test_roster_modes_only_use_demonstrations_in_protected_inner_construction(self):
        for mode in ("pool", "neighbors"):
            sim = Simulations("http://localhost", 250)
            with (
                self.subTest(mode=mode),
                patch(
                    "mzq_search.search_sim._run_batch",
                    side_effect=lambda u, qs, t: [controller_result(q) for q in qs],
                ),
                patch("mzq_search.optimize.expert_starts", wraps=expert_starts) as proposals,
            ):
                report = optimize(
                    template(),
                    mode,
                    sim,
                    pool=POOL,
                    width=2,
                    teams=4,
                    rounds=2,
                    moves=6,
                    confirm=2,
                    holdout=3,
                    inner_budget=55,
                    expert_model=demo(),
                )
            self.assertTrue(proposals.call_args_list)
            for call in proposals.call_args_list:
                self.assertNotEqual(call.args[2], report["discovery_seed"])
                self.assertEqual(call.kwargs["model"], demo())
            self.assertLessEqual(report["simulations"], 250)

    def test_cli_reads_external_file_and_records_hash(self):
        with TemporaryDirectory() as td:
            td = Path(td)
            (td / "model.json").write_text(json.dumps(demo()))
            (td / "battle.json").write_text(json.dumps(template()))
            parser = ArgumentParser()
            add_parser(parser.add_subparsers())
            args = parser.parse_args(
                [
                    "optimize",
                    "construct",
                    str(td / "battle.json"),
                    "--expert-model",
                    str(td / "model.json"),
                    "--out",
                    str(td / "out"),
                    "--budget",
                    "80",
                    "--width",
                    "2",
                    "--rounds",
                    "2",
                    "--moves",
                    "3",
                    "--confirm",
                    "1",
                    "--holdout",
                    "2",
                ]
            )
            with (
                patch(
                    "mzq_search.search_sim._run_batch",
                    side_effect=lambda u, qs, t: [controller_result(q) for q in qs],
                ),
                patch("builtins.print"),
            ):
                run(args)
            report = json.loads((td / "out" / "report.json").read_text())
            self.assertEqual(report["expert_model_sha256"], fingerprint(demo()))
            self.assertLessEqual(report["simulations"], 80)
            initial = next(s for s in report["stages"] if s["stage"] == "survival-starts")["teams"][0]
            trials = initial["training_candidates"]
            self.assertTrue(trials)
            self.assertEqual(len({row["sha256"] for row in trials}), len(trials))
            self.assertLessEqual(len(trials), initial["budget"] // 2)
            self.assertLessEqual(initial["ordinary_budget"] + len(trials), initial["budget"])
