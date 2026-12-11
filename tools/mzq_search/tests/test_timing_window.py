import unittest

from mzq_search.timing_window import analyze, last_ub_sweep


def obs(frame, scores, keys=(1, 2)):
    return {"frame": frame, "runs": [
        {"battle": key, "settlement": 100 + key, "draws": 20, "blue": score,
         "warnings": [], "actual": [frame, frame + .001]}
        for key, score in zip(keys, scores)]}


class TimingWindowTests(unittest.TestCase):
    def test_contiguous_only_and_reordered_seed_pairs(self):
        rows = [obs(8, [90, 140]), obs(10, [100, 150]), obs(11, [148, 99], (2, 1)),
                obs(12, [1000, 147]), obs(14, [100, 150])]
        result = analyze(rows, 10, 2)
        self.assertEqual(result["tested_passing_intervals"], [[10, 11], [14, 14]])
        self.assertEqual(result["left_neighbor"]["status"], "untested")
        self.assertEqual(result["right_neighbor"]["status"], "mixed_drop")
        self.assertEqual(result["frames"][0]["status"], "all_drop")
        self.assertEqual(result["untested_ranges_within_scan"], [[9, 9], [13, 13]])

    def test_anchor_order_and_execution_checks(self):
        rows = [obs(f, [123, 456]) for f in range(3, 7)]
        rows[1]["runs"][0]["actual"].reverse()
        rows[2]["runs"][1]["actual"][0] += 1
        rows[3]["runs"][0]["actual"] = [6, 6]
        result = analyze(rows, 3, 0)
        self.assertTrue(all(r["status"] == "execution_mismatch_or_missing" for r in result["frames"][1:]))

    def test_warning_coverage_and_draws(self):
        rows = [obs(f, [100, 99]) for f in range(4)]
        rows[1]["runs"][0]["warnings"] = ["miss"]
        del rows[2]["runs"][0]["warnings"]
        rows[3]["runs"][0]["draws"] += 1
        result = analyze(rows, 0, 0)
        self.assertEqual([r["status"] for r in result["frames"]],
                         ["within_tolerance", "warning", "warnings_unknown", "unpaired"])
        self.assertEqual(result["left_neighbor"]["status"], "outside_frame_domain")

    def test_positional_report_and_single_sample(self):
        row = {"frame": 40, "blue": [22], "warn": [[]], "actual": [40, 40.001]}
        with self.assertRaisesRegex(ValueError, "assume-paired-order"):
            analyze([row], 40, 5)
        result = analyze([row], 40, 5, assume_paired_order=True)
        self.assertTrue(result["single_sample"])
        self.assertEqual(result["order_evidence"], "one_representative_per_frame")

    def test_last_ub_native_rows_keep_gap_and_ignore_prior_casts(self):
        records = [{"label": label, "battle": seed, "settlement": seed+10, "draws": 10,
                    "blue": 30+seed, "warnings": [], "exact": True, "ubs": [[1], [2, f]]}
                   for label, f in [("early", 10), ("late", 13)] for seed in (1, 3)]
        def run():
            rows = last_ub_sweep(records, {"early": 10, "late": 13}, [1])
            return analyze(rows, 10, 0)
        self.assertEqual(run()["tested_passing_intervals"], [[10, 10], [13, 13]])
        self.assertEqual(run()["untested_ranges_within_scan"], [[11, 12]])
        records[-1]["ubs"][1] = [2]  # prior cast remains; the planned last UB did not fire
        self.assertEqual(run()["frames"][-1]["status"], "execution_mismatch_or_missing")
        records[-1]["exact"] = False
        self.assertEqual(run()["frames"][-1]["status"], "warning")
        with self.assertRaisesRegex(ValueError, "every input label"):
            last_ub_sweep(records, {"late": 13}, [1])

    def test_settlement_resampling_only(self):
        row = obs(33, [44, 55])
        row["runs"][1]["battle"] = row["runs"][0]["battle"]
        report = analyze([row], 33, 0)
        self.assertEqual(report["battle_seed_count"], 1)
        self.assertEqual(report["settlement_seed_count"], 2)

    def test_incomplete_or_duplicate_records(self):
        bad = obs(8, [50, 50], (1, 1))
        for rows in ([bad], [obs(8, [5]), obs(8, [6])], [{"frame": 8, "mean": 99}],
                     [obs(8, [True])], [obs(8, [4]), {"frame": 7, "mean": 99}]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                analyze(rows, 8, 0, assume_paired_order=True)
