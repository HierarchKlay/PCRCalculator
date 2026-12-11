import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from zipfile import ZipFile

from mzq_search.snapshot_check import check_snapshot, main


def arms():
    a = {"name": "early", "applied": [[0, 1, 38]], "boss": [10, 40],
         "physical_buffs": [[39, 11, 21, 75, 31], [39, 12, 21, 75, 31], [37, 11, 22, 30, 34]],
         "snapshot": [[10, 11, -100], [40, 11, -180], [40, 12, -108]],
         "end": 89, "warn": [], "score": 400, "white": 300}
    b = deepcopy(a)
    b.update(name="late", applied=[[0, 1, 40]], score=411, white=298)
    for i in range(2):
        b["physical_buffs"][i][0] = 41
    b["snapshot"][1][-1], b["snapshot"][2][-1] = -162, -90
    return [a, b]


def compare(data):
    return check_snapshot(data, "early", "late", 2, 21, 31, [11, 12])


class SnapshotTests(unittest.TestCase):
    def test_actual_receipts_equal_grants_and_signed_changes(self):
        result = compare(arms())
        self.assertTrue(result["observed_straddle"])
        self.assertEqual([r["after_minus_before_attack_change"] for r in result["targets"]], [18, 18])
        self.assertEqual(result["first_blue"]["delta"], 11)
        self.assertEqual(result["white_damage"]["delta"], -2)
        self.assertEqual(result["edits"], [{"lane0": 0, "ordinal0": 1, "before": 38, "after": 40}])

    def test_do_not_impute_unobservable_order_incidental_difference_or_new_recipient(self):
        for mutate in (
            lambda b: b["physical_buffs"][1].__setitem__(0, 40),
            lambda b: b["physical_buffs"][0].__setitem__(3, 74),
            lambda b: b["physical_buffs"][0].__setitem__(1, 15),
            lambda b: b["physical_buffs"].append([41, 15, 21, 75, 31]),
            lambda b: b["physical_buffs"][0].__setitem__(4, 35),
            lambda b: b["boss"].append(60),
            lambda b: b["applied"][0].__setitem__(2, 42),
            lambda b: b["physical_buffs"][2].__setitem__(3, 31),
            lambda b: b["snapshot"][0].__setitem__(2, -90),
            lambda b: b["applied"].append([1, 1, 44]),
            lambda b: b.update(applied=[[0, 1, 38]]),
            lambda b: b["snapshot"].append([40, 11, -2]),
            lambda b: b["snapshot"].pop(),
            lambda b: b["warn"].append("missed"),
            lambda b: b.update(end=87),
        ):
            with self.subTest(mutate=mutate):
                data = arms()
                mutate(data[1])
                self.assertFalse(compare(data)["observed_straddle"])

    def test_no_change_in_attack_is_a_valid_observation(self):
        a, b = arms()
        b["snapshot"] = a["snapshot"]
        b.pop("white")
        r = compare([a, b])
        self.assertTrue(r["observed_straddle"])
        self.assertEqual(r["targets"][0]["after_minus_before_attack_change"], 0)
        self.assertIsNone(r["white_damage"]["delta"])

    def test_malformed_inputs(self):
        for mutate in (lambda a: a.update(applied=[[True, 1, 38]]),
                       lambda a: a.update(physical_buffs=[[39, 11]]),
                       lambda a: a.update(boss=[40, 40])):
            data = arms()
            mutate(data[0])
            with self.assertRaises(ValueError):
                compare(data)
        with self.assertRaises(ValueError):
            compare(arms() + [arms()[1]])

    def test_read_archived_and_extracted_examples(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            payload = json.dumps(arms()).encode("utf-8-sig")
            (tmp / "data.json").write_bytes(payload)
            with ZipFile(tmp / "data.zip", "w") as z:
                z.writestr("nested/sample.json", payload)
            for path in ([str(tmp / "data.json")],
                         [str(tmp / "data.zip"), "--member", "nested/sample.json"]):
                out = io.StringIO()
                with redirect_stdout(out):
                    main(path + ["--before", "early", "--after", "late", "--boss-ub", "2",
                                 "--source", "21", "--action", "31", "--targets", "11", "12"])
                self.assertTrue(json.loads(out.getvalue())["observed_straddle"])


if __name__ == "__main__":
    unittest.main()
