"""End-to-end search with the actual scheduler, cache, response validator and CLI checkpoints."""

from argparse import ArgumentParser
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mzq_search.optimize import fingerprint, optimize
from mzq_search.search_cli import add_parser, run
from mzq_search.search_sim import Simulations


PRIVATE_FRAME = 4333.123
POOL = [{"unitId": i, "level": i + 20} for i in range(1, 9)]


def template():
    return {
        "PlayerList": list(reversed(deepcopy(POOL[:5]))),
        "BattleTime": 90,
        "GuildEnemyList": [900],
        "UBExecTimeList": [[PRIVATE_FRAME], [], [], [], [], []],
        "Settings": {"RandomSeed": 321},
    }


def controller_result(q):
    players = sorted(q["PlayerList"], key=lambda p: -p["unitId"])
    toggles = q.get("SetToggles") or [False] * 5
    casts = []
    for index, player in enumerate(players):
        unit = player["unitId"]
        row = list(q["UBExecTimeList"][index])
        if q.get("IsAutoMode") or toggles[index]:
            row = [unit * 60 + (0 if toggles[index] else 18), 600 + unit * 10]
        casts.append(row)
    seed = q["Settings"]["RandomSeed"]
    score = (
        sum(p["unitId"] for p in players) * 100 + sum(sum(map(int, row)) for row in casts) + seed % 41
    )
    return {
        "Success": True,
        "Result": 2,
        "CurrentSeed": seed,
        "OnceResult": {"currentDamage": score},
        "BattleFrames": 5399,
        "PlayerList": players,
        "Stats": {"TotalDamage": score, "UBTime": casts},
    }


class OptimizerIntegrationTests(unittest.TestCase):
    def test_all_modes_search_then_freeze_before_independent_validation(self):
        for mode in ("improve", "construct", "neighbors", "pool"):
            with self.subTest(mode=mode):
                q = template()
                if mode != "improve":
                    # A positional template is allowed to arrive in inventory order.
                    q["PlayerList"].reverse()
                    q["SemanUBSequenceData"] = {"sentinel": PRIVATE_FRAME}
                    q["SemanUBExecTimeList"] = [[PRIVATE_FRAME]]
                    q["EventControls"] = [[5, PRIVATE_FRAME, 31, 1]]
                original = deepcopy(q)
                files, calls = {}, []

                def transport(url, payload, timeout):
                    calls.extend((deepcopy(r), "frozen" in files) for r in payload)
                    return [controller_result(r) for r in payload]

                sim = Simulations("http://localhost", 72, batch_size=3)
                roster = (
                    {"pool": POOL, "locked": [1], "excluded": [8]}
                    if mode in ("neighbors", "pool")
                    else {}
                )
                with patch("mzq_search.search_sim._run_batch", side_effect=transport):
                    result = optimize(
                        q,
                        mode,
                        sim,
                        width=2,
                        teams=4,
                        moves=4,
                        rounds=2,
                        confirm=2,
                        holdout=4,
                        checkpoint=files.update,
                        **roster,
                    )
                self.assertEqual(q, original)
                self.assertEqual(result["simulations"], len(calls))
                self.assertLessEqual(len(calls), sim.budget)
                self.assertEqual(result["frozen_sha256"], fingerprint(files["frozen"][0]))
                self.assertEqual(result["status"], "complete")
                before = {r["Settings"]["RandomSeed"] for r, frozen in calls if not frozen}
                after = {r["Settings"]["RandomSeed"] for r, frozen in calls if frozen}
                paired = result["holdout"]["paired"]
                self.assertEqual(after, {v["seed"] for v in paired})
                self.assertEqual(len(after), 4)
                self.assertEqual(before, {result["discovery_seed"], *result["confirm_seeds"]})
                self.assertTrue(before.isdisjoint(after))
                for v in paired:
                    for key, field in (("baseline", "baseline"), ("frozen", "winner")):
                        req = dict(files[key][0], Settings={"RandomSeed": v["seed"]})
                        self.assertEqual(v[field], controller_result(req)["OnceResult"]["currentDamage"])
                    self.assertEqual(v["delta"], v["winner"] - v["baseline"])
                self.assertEqual(files["baseline"][0]["GuildEnemyList"], [900])
                if mode == "improve":
                    self.assertEqual(files["baseline"], [original])
                else:
                    for r, _ in calls:
                        self.assertNotIn(
                            PRIVATE_FRAME, [t for lane in r["UBExecTimeList"] for t in lane]
                        )
                        self.assertFalse(
                            any(
                                k in r
                                for k in ("EventControls", "SemanUBExecTimeList", "SemanUBSequenceData")
                            )
                        )
                    self.assertTrue(all(files["baseline"][0]["SetToggles"]))
                if roster:
                    self.assertGreater(result["screened_teams"], 1)
                    for entry in result["teams"]:
                        self.assertIn(1, entry["team"])
                        self.assertNotIn(8, entry["team"])
                        if mode == "neighbors":
                            self.assertLessEqual(len(set(entry["team"]) - set(range(1, 6))), 1)
                else:
                    self.assertEqual(result["screened_teams"], 1)

    def test_pool_starts_from_boss_and_account_without_five_placeholder_units(self):
        environment = {"GuildEnemyList": [900], "BattleTime": 90, "Settings": {}}
        sim = Simulations("http://localhost", 68)
        with patch(
            "mzq_search.search_sim._run_batch",
            side_effect=lambda u, qs, timeout: [controller_result(q) for q in qs],
        ):
            result = optimize(
                environment,
                "pool",
                sim,
                pool=POOL,
                cohorts=[[1, 2, 3, 4, 5]],
                teams=4,
                width=2,
                rounds=2,
                moves=5,
                confirm=2,
                holdout=3,
                genesis=True,
            )
        self.assertEqual(result["feasible_teams"], 56)
        self.assertEqual(result["screened_teams"], 4)
        self.assertLessEqual(sim.used, sim.budget)
        self.assertEqual(len(result["holdout"]["paired"]), 3)

    def test_insufficient_budget_is_rejected_before_simulation(self):
        sim = Simulations("http://localhost", 9)
        with patch("mzq_search.search_sim._run_batch") as batch:
            with self.assertRaisesRegex(ValueError, "budget"):
                optimize(template(), "construct", sim, width=2, confirm=1, holdout=2)
        batch.assert_not_called()
        self.assertEqual(sim.used, 0)

    def test_failed_validation_retains_frozen_checkpoint_without_reporting_success(self):
        with TemporaryDirectory() as td:
            path = Path(td)
            source, out = path / "q.json", path / "result"
            source.write_text(json.dumps([template()]), encoding="utf-8")
            parser = ArgumentParser()
            add_parser(parser.add_subparsers())
            args = parser.parse_args(
                [
                    "optimize",
                    "improve",
                    str(source),
                    "--out",
                    str(out),
                    "--budget",
                    "30",
                    "--width",
                    "2",
                    "--rounds",
                    "1",
                    "--moves",
                    "3",
                    "--confirm",
                    "1",
                    "--holdout",
                    "2",
                ]
            )

            def interrupt_at_holdout(url, payload, timeout):
                if (out / "frozen.json").exists():
                    raise RuntimeError("synthetic transport failure")
                return [controller_result(r) for r in payload]

            with patch("mzq_search.search_sim._run_batch", side_effect=interrupt_at_holdout):
                with self.assertRaisesRegex(RuntimeError, "synthetic transport failure"):
                    run(args)
            report = json.loads((out / "report.json").read_text())
            self.assertEqual(report["status"], "incomplete")
            self.assertGreater(report["simulations"], 0)
            self.assertLessEqual(report["simulations"], args.budget)
            self.assertNotIn("holdout", report)
            self.assertEqual(json.loads((out / "baseline.json").read_text()), [template()])
            self.assertEqual(len(json.loads((out / "frozen.json").read_text())), 1)
