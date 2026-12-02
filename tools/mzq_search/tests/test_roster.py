import itertools
import unittest

from mzq_search.roster import RosterSpace


class RosterTests(unittest.TestCase):
    def setUp(self):
        self.pool = [{"unitId": i, "level": 300 + i} for i in range(1, 13)]
        self.ref = (1, 2, 3, 4, 5)

    def test_exact_strata_including_new_lock_and_excluded_original(self):
        space = RosterSpace(self.pool, self.ref, locked=[1, 6], excluded=[5], max_swaps=2, seed=91)
        want = {
            t
            for t in itertools.combinations(range(1, 13), 5)
            if 1 in t and 6 in t and 5 not in t and len(set(t) - set(self.ref)) <= 2
        }
        all_teams = space.initial(1000)
        self.assertEqual(space.count, len(want))
        self.assertEqual(len(all_teams), len(want))
        self.assertEqual(set(all_teams), want)
        self.assertEqual(space.initial(8), all_teams[:8])

    def test_large_space_and_reference(self):
        pool = [{"unitId": i} for i in range(1, 501)]
        a = RosterSpace(pool, self.ref, seed=5)
        self.assertGreater(a.count, 100_000_000)
        self.assertEqual(a.initial(3)[0], self.ref)
        self.assertEqual(a.initial(5), RosterSpace(reversed(pool), self.ref, seed=5).initial(5))
        self.assertEqual(a.initial(0), [])
        self.assertEqual(RosterSpace(pool, self.ref, max_swaps=0).initial(7), [self.ref])

    def test_local_expansion_preserves_all_constraints(self):
        s = RosterSpace(self.pool, self.ref, locked=[1], excluded=[11], max_swaps=2)
        parents = [self.ref, (1, 2, 3, 4, 6)]
        seen = {(1, 2, 3, 4, 7)}
        got = s.expand(parents, 10000, seen)
        allowed = {t for t in s.initial(s.count) if any(len(set(t) - set(p)) == 1 for p in parents)}
        self.assertEqual(set(got), allowed.difference(parents, seen))
        self.assertEqual(len(got), len(set(got)))

    def test_infeasible_constraints_raise(self):
        for kwargs in [
            {"locked": [1], "excluded": [1]},
            {"locked": [20]},
            {"reference": (1, 2, 3)},
            {"max_swaps": 1},
            {"reference": self.ref, "max_swaps": 0, "locked": [6]},
        ]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                RosterSpace(self.pool, **kwargs)

    def test_request_clears_all_old_slot_policies_and_preserves_account(self):
        s = RosterSpace(self.pool)
        base = {
            "PlayerList": self.pool[:5],
            "SemanUBSequenceData": [3],
            "UBExecTimeList": [[6]],
            "SemanUBExecTimeList": [[1]],
            "WaveGroupId": 138,
            "EventControls": [[0]],
            "ToMaxUnitAttr": False,
            "MasterSkillNodeLevels": {"110": 1},
            "IsSemanMode": True,
        }
        q = s.request(base, (9, 7, 8, 1, 3))
        self.assertEqual([p["unitId"] for p in q["PlayerList"]], [1, 3, 7, 8, 9])
        self.assertEqual(q["WaveGroupId"], 138)
        self.assertEqual(q["MasterSkillNodeLevels"], base["MasterSkillNodeLevels"])
        self.assertTrue(q["IsSetMode"])
        self.assertFalse(q["IsSemanMode"])
        self.assertEqual(q["UBExecTimeList"], [[]] * 6)
        self.assertNotIn("SemanUBSequenceData", q)
        self.assertNotIn("EventControls", q)
        q["PlayerList"][0]["level"] = 1
        q["UBExecTimeList"][0].append(60)
        self.assertEqual(q["UBExecTimeList"][1], [])
        self.assertEqual(base["UBExecTimeList"], [[6]])
        self.assertEqual(s.units[1]["level"], 301)

    def test_cohorts_mix_homogeneous_and_unrestricted_starts(self):
        s = RosterSpace(self.pool, seed=87)
        groups = [list(range(1, 7)), list(range(7, 13))]
        sample = s.initial(7, groups)
        self.assertEqual(sample[0], s.initial(1)[0])
        self.assertTrue(set(sample[1]) <= set(groups[0]))
        self.assertTrue(set(sample[3]) <= set(groups[1]))
        self.assertEqual(len(set(sample[5]).intersection(groups[0])), 4)
        self.assertEqual(len(set(sample)), 7)
        self.assertEqual(s.initial(4, groups), sample[:4])

    def test_cohort_sampling_honors_radius_lock_and_exclusion(self):
        s = RosterSpace(self.pool, self.ref, locked=[1], excluded=[12], max_swaps=1)
        groups = [(1, 3, 5, 8, 12), (2, 4, 6, 9, 10)]
        self.assertEqual(s.initial(1, groups), [self.ref])
        self.assertEqual(set(s.initial(1000, groups)), set(s.initial(s.count)))
        self.assertEqual(s.initial(0, groups), [])
        with self.assertRaisesRegex(ValueError, "cohorts"):
            s.initial(3, [(1, 99)])

    def test_diversity_reserves_a_slot_for_a_distinct_team(self):
        scored = [(self.ref, 100), ((1, 2, 3, 4, 6), 99), ((6, 7, 8, 9, 10), 80)]
        self.assertEqual(RosterSpace.diverse_best(scored, 2), [self.ref, (6, 7, 8, 9, 10)])


if __name__ == "__main__":
    unittest.main()
