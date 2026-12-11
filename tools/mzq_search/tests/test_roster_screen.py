import io
import unittest

from mzq_search.roster_screen import shortlist


HEADER = "unit_ids,stratum,raw_damage,end_frame,battle_seed\n"
ROWS = [
    "9/2/3/4/5,A,101,119,8\n",
    "1/9/3/4/5,A,100,119,8\n",
    "1/8/3/4/5,A,99,119,8\n",
    "1/2/3/7/5,B,32,119,8\n",
    "1/2/3/4/6,B,30,99,8\n",
    "1/2/3/4/5,B,25,119,8\n",
]


def run(rows=ROWS, header=HEADER, **kwargs):
    return shortlist(io.StringIO(header + "".join(rows)),
                     **dict(dict(keep=3, end_frame=119), **kwargs))


class RosterScreenTest(unittest.TestCase):
    def test_keep_distinct_stratum_and_repair_candidate(self):
        rep = run(protect=["6/4/3/2/1"], per_stratum=1)
        c = rep["candidates"]
        self.assertEqual([r["screen_rank"] for r in c], [1, 4, 5])
        self.assertEqual(c[0]["unit_ids"], [9, 2, 3, 4, 5])
        self.assertEqual(c[2]["selection_reason"], "protected")
        self.assertFalse(c[2]["reached_end_frame"])
        self.assertNotIn("survived", c[0])
        self.assertEqual(rep["strata"]["B"], dict(screened=3, shortlisted=2, reached_end_frame=2))

    def test_reserved_exploration_reproducible_and_score_independent(self):
        a = run(keep=4, explore_per_stratum=1, explore_seed=1)
        b = run(rows=ROWS[::-1], keep=4, explore_per_stratum=1, explore_seed=1)
        self.assertEqual(a, b)
        self.assertEqual([r["selection_reason"] for r in a["candidates"]].count("stratum_exploration"), 2)
        with self.assertRaisesRegex(ValueError, "reservations need 4"):
            run(keep=3, explore_per_stratum=1)

    def test_out_of_budget_absent_or_duplicate_team(self):
        with self.assertRaisesRegex(ValueError, "reservations"):
            run(keep=1)
        with self.assertRaisesRegex(ValueError, "absent"):
            run(protect=["2/3/4/5/6"])
        with self.assertRaisesRegex(ValueError, "duplicate roster"):
            run(rows=ROWS+["2/1/3/4/5,C,900,119,8\n"])

    def test_seed_metadata_and_native_columns(self):
        header = "光人数,90秒或提前结束白字,实际终帧,角色ID（前到后）,白字排名（种子7）\n"
        rep = run(header=header, rows=["0,40,119,1/2/3/4/5,1\n"])
        self.assertEqual(rep["battle_seed"], 7)
        self.assertEqual(rep["shortlisted"], 1)
        with self.assertRaisesRegex(ValueError, "single battle seed"):
            run(battle_seed=7)
        with self.assertRaisesRegex(ValueError, "single battle seed"):
            run(rows=[*ROWS, "1/2/6/7/8,C,0,119,9\n"])
        with self.assertRaisesRegex(ValueError, "declare"):
            run(header="unit_ids,stratum,raw_damage,end_frame\n", rows=["1/2/3/4/5,B,12,40\n"])
        rep = run(header="unit_ids,stratum,raw_damage,end_frame\n",
                  rows=["1/2/3/4/5,B,12,40\n"], battle_seed=0)
        self.assertEqual(rep["battle_seed"], 0)

    def test_malformed_frame_score_or_roster(self):
        for row in ["1/2/3/4/5,B,33,120,8\n", "1/2/3/4/4,B,33,119,8\n",
                    "1/2/3/4/5,B,-1,119,8\n", "1/2/3/4/5,,1,119,8\n"]:
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "line 2"):
                run(rows=[row])
