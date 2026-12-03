import json
import tempfile
import unittest
from contextlib import redirect_stderr
from copy import deepcopy
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from mzq_search.axis_factorial import design_arms, main, run_factorial


def fixture():
    base = {
        "PlayerList": [{"unitId": i} for i in range(1, 6)], "GuildEnemyList": [7],
        "BattleTime": 4, "IsAutoMode": False, "SetToggles": [False] * 5,
        "UBExecTimeList": [[10, 50.001], [50, 120], [], [], [], [50.002]],
    }
    a, b = deepcopy(base), deepcopy(base)
    a["UBExecTimeList"][0][0] = 11
    b["UBExecTimeList"][1][1] = 121
    return base, a, b


def engine(url, samples, timeout):
    responses = []
    for q in samples:
        seed = q["Settings"]["RandomSeed"]
        axis = q["UBExecTimeList"]
        a, b = int(axis[0][0] == 11), int(axis[1][1] == 121)
        interaction = 10 if seed == 17 else -2
        damage = 100 + seed + 5 * a - 3 * b + interaction * a * b
        responses.append({"Success": True, "Result": 2, "BattleFrames": 239,
                          "CurrentSeed": seed, "PlayerList": q["PlayerList"],
                          "Stats": {"UBTime": axis[:5]}, "OnceResult": {"currentDamage": damage}})
    return responses


class AxisFactorialTests(unittest.TestCase):
    @patch("mzq_search.search_sim._run_batch", side_effect=engine)
    def test_paired_interaction_and_preserved_encoded_operations(self, oracle):
        inputs = fixture()
        original = deepcopy(inputs)
        r = run_factorial(*inputs, [17, 43], "http://localhost")
        self.assertEqual(r["simulation_count"], 8)
        self.assertEqual(r["edits"]["B"], [{"lane": 2, "ordinal": 2, "unitId": 2, "from": 120, "to": 121}])
        self.assertEqual([t["interaction"] for t in r["trials"]], [10, -2])
        self.assertEqual(r["paired_means"], {"D0": 130, "DA": 135, "DB": 127, "DAB": 136, "interaction": 4})
        self.assertEqual(inputs, original)
        for seed, call in zip((17, 43), oracle.call_args_list):
            _, batch, _ = call.args
            self.assertEqual([q["Settings"]["RandomSeed"] for q in batch], [seed] * 4)
            for q in batch:
                self.assertTrue(q["Settings"]["UseFixedRandomSeed"])
                self.assertEqual(q["RepeatCount"], 1)
                self.assertEqual(q["UBExecTimeList"][-1], [50.002])
                self.assertEqual(q["UBExecTimeList"][0][-1], 50.001)

    def test_rejects_confounds_shape_bounds_noop_overlap_and_wrong_modes(self):
        for mutate in (
            lambda q: q.update(BattleTime=3), lambda q: q["UBExecTimeList"][0].pop(),
            lambda q: q["UBExecTimeList"].append([]),
            lambda q: q["UBExecTimeList"][1].__setitem__(1, 240),
            lambda q: q["UBExecTimeList"][1].__setitem__(1, -1),
            lambda q: q["UBExecTimeList"][1].__setitem__(1, True),
            lambda q: q["UBExecTimeList"][-1].__setitem__(0, 51),
            lambda q: q["UBExecTimeList"][0].__setitem__(0, 11),
            lambda q: q["UBExecTimeList"][1].__setitem__(1, 120),
            lambda q: q["UBExecTimeList"][1].__setitem__(1, 120.00000001),
        ):
            baseline, a, b = fixture()
            mutate(b)
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                design_arms(baseline, a, b)
        for key, value in (("IsAutoMode", True), ("UseSequenceUB", True), ("EventControls", [[1, 2]]),
                           ("SetToggles", [True] * 5)):
            inputs = fixture()
            for q in inputs:
                q[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                design_arms(*inputs)

    def test_cross_factor_collisions_and_crossed_order(self):
        base, a, b = fixture()
        a["UBExecTimeList"][0][0] = 50.0005
        b["UBExecTimeList"][1][1] = 50.0005
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            design_arms(base, a, b)
        base, a, b = fixture()
        a["UBExecTimeList"][0][0] = 40
        b["UBExecTimeList"] = deepcopy(base["UBExecTimeList"])
        b["UBExecTimeList"][0][1] = 30
        with self.assertRaisesRegex(ValueError, "order"):
            design_arms(base, a, b)

    def test_bom_single_item_array_protects_inputs_and_existing_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / name for name in ("base.json", "a.json", "b.json")]
            for q, path in zip(fixture(), paths):
                path.write_text(json.dumps([q]), encoding="utf-8-sig")
            args = [*map(str, paths), "--seeds", "17", "--out"]
            output = Path(tmp) / "report.json"
            with patch("mzq_search.search_sim._run_batch", side_effect=engine):
                main(args + [str(output)])
            self.assertEqual(json.loads(output.read_text())["trials"][0]["interaction"], 10)
            with patch("mzq_search.search_sim._run_batch") as oracle, redirect_stderr(StringIO()):
                for existing in (output, paths[0]):
                    with self.assertRaises(SystemExit) as error:
                        main(args + [str(existing)])
                    self.assertEqual(error.exception.code, 1)
                oracle.assert_not_called()

    @patch("mzq_search.search_sim._run_batch", side_effect=RuntimeError("unreachable"))
    def test_invalid_seeds_and_failed_arm(self, oracle):
        for seeds in ([], [17, 17], [2**31], [False]):
            with self.subTest(seeds=seeds), self.assertRaises(ValueError):
                run_factorial(*fixture(), seeds, "http://localhost")
        oracle.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "unreachable"):
            run_factorial(*fixture(), [17], "http://localhost")


if __name__ == "__main__":
    unittest.main()
