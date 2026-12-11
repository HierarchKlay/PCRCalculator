import csv
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from mzq_search.cycle_tradeoff import build_timing_factorial, compare_cycles, main


def paired():
    return [{"战斗种子": 2, "结算种子": j, "A": a, "B": b}
            for j, a, b in [(11, 103, 91), (12, 100, 110), (13, 101, 101)]]


def tp(arm, role, casts, ready):
    return {"方案": arm, "角色": role, "实放帧": json.dumps(casts),
            "跨满帧": json.dumps(ready), "终盘TP": "49", "全刀溢出": "19.25"}


def phase(arm, first, second):
    return {"方案": arm, "0–10": first, "10–20": second, "总白字": first + second}


def cells():
    return {"cases": {label: {"diag": {"b": 999}, "mean": -1,
                              "paired": [[23, j + 1, score, True, 1199, [], []]
                                         for j, score in enumerate(values)]}
                      for label, values in [("原配置原时序", (100, 200)), ("只改配置", (102, 199)),
                                             ("只改时序", (120, 225)), ("配置时序都改", (125, 229))]}}


class CycleTradeoffTests(unittest.TestCase):
    def test_team_score_separate_from_role_and_segment_diagnostics(self):
        actors = [tp("A", "carry", [31], [29]), tp("B", "carry", [25, 35.001], [20, 32]),
                  tp("A", "retired", [], []), tp("B", "new", [], [])]
        report = compare_cycles(paired(), "A", "B", tp_rows=actors,
                                phase_rows=[phase("B", 20, 38), phase("A", 10, 50)])
        self.assertEqual(report["extra_casts_with_lower_mean"], ["carry"])
        info = report["representative_actor_tp"]
        self.assertIsNone(info["retired"]["candidate"])
        self.assertIsNone(info["new"]["cast_count_delta"])
        self.assertEqual(info["carry"]["candidate"]["casts"][-1], 35.001)
        self.assertEqual([r["delta"] for r in report["representative_white_by_window"]], [10, -12])
        self.assertEqual(report["scoring"]["delta"],
                         {"mean": -2/3, "min": -12, "max": 10, "wins": 1, "ties": 1, "losses": 1})

    def test_missing_diagnostics_and_zero_casts_are_distinct(self):
        r = compare_cycles(paired(), "A", "B")
        self.assertIsNone(r["representative_actor_tp"])
        self.assertIsNone(r["extra_casts_with_lower_mean"])
        self.assertIsNone(r["representative_white_by_window"])
        a = tp("A", "support", [], [])
        b = tp("B", "support", [], [])
        r = compare_cycles(paired(), "A", "B", tp_rows=[a, b])
        self.assertEqual(r["representative_actor_tp"]["support"]["cast_count_delta"], 0)

    def test_reject_duplicate_pairs_missing_scores_or_bad_cast_records(self):
        rows = paired()
        for invalid in ([], rows + rows[:1], [dict(rows[0], A=True)], [dict(rows[0], B="-1")]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                compare_cycles(invalid, "A", "B")
        with self.assertRaises(KeyError):
            compare_cycles(rows, "A", "missing")
        with self.assertRaises(ValueError):
            compare_cycles(rows, "A", "A")
        a = tp("A", "one", [16], [9])
        b = tp("B", "one", [16], [9])
        for actors in ([a], [a, a, b], [a, dict(b, 实放帧="[1,0]")],
                       [a, dict(b, 终盘TP="nan")], [a, dict(b, 跨满帧="3")]):
            with self.subTest(actors=actors), self.assertRaises(ValueError):
                compare_cycles(rows, "A", "B", tp_rows=actors)

    def test_reject_missing_window_bad_totals_or_mismatched_duration(self):
        a = phase("A", 2, 8)
        b = phase("B", 4, 6)
        for phases in ([a, a, b], [a], [a, dict(b, 总白字=9)],
                       [a, {"方案": "B", "0–9": 5, "10–20": 5, "总白字": 10}],
                       [a, {"方案": "B", "0–30": 10, "总白字": 10}]):
            with self.subTest(phases=phases), self.assertRaises(ValueError):
                compare_cycles(paired(), "A", "B", phase_rows=phases)

    def test_four_cells_use_paired_measurements_and_preserve_status(self):
        evidence = cells()
        evidence["cases"]["配置时序都改"]["paired"].reverse()
        evidence["cases"]["只改时序"]["paired"][0][3] = False
        before = deepcopy(evidence)
        r = build_timing_factorial(evidence)
        self.assertEqual(r["effects"]["interaction"]["mean"], 4)
        self.assertEqual(r["effects"]["build_at_original_timing"]["mean"], 0.5)
        self.assertEqual(r["effects"]["build_at_new_timing"]["mean"], 4.5)
        self.assertEqual(r["effects"]["timing_at_original_build"]["mean"], 22.5)
        self.assertEqual(r["effects"]["timing_at_new_build"]["mean"], 26.5)
        self.assertEqual(r["effects"]["joint"]["mean"], 27)
        self.assertFalse(r["trials"][0]["source_status"]["只改时序"][0])
        self.assertEqual(evidence, before)

    def test_four_cells_refuse_mismatch_or_duplicated_seed_pair(self):
        for mutate in (
            lambda rows: rows.pop(),
            lambda rows: rows.append(rows[0]),
            lambda rows: rows[0].__setitem__(0, 99),
            lambda rows: rows[0].__setitem__(1, 99),
            lambda rows: rows[0].__setitem__(2, True),
        ):
            evidence = cells()
            mutate(evidence["cases"]["只改配置"]["paired"])
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                build_timing_factorial(evidence)

    def test_utf8_bom_csv_and_json_archive_commands(self):
        with TemporaryDirectory() as tmp:
            zpath = Path(tmp) / "bundle.zip"
            output = io.StringIO()
            writer = csv.DictWriter(output, fieldnames=paired()[0].keys())
            writer.writeheader()
            writer.writerows(paired())
            with ZipFile(zpath, "w") as out:
                out.writestr("pairs.csv", output.getvalue().encode("utf-8-sig"))
                out.writestr("实验/four.json", json.dumps(cells()).encode("utf-8-sig"))
                out.writestr("ambiguous.csv", "战斗种子,结算种子,A,A,B\n1,2,3,4,5\n")
            for argv, key in [(["compare", f"{zpath}!pairs.csv", "A", "B"], "scoring"),
                              (["factorial", f"{zpath}!实验/four.json"], "effects")]:
                with redirect_stdout(io.StringIO()) as result:
                    main(argv)
                self.assertIn(key, json.loads(result.getvalue()))
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main(["compare", f"{zpath}!ambiguous.csv", "A", "B"])


if __name__ == "__main__":
    unittest.main()
