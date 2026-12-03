import unittest

from mzq_search.frameworks import FACETS, affinity, prepare, retrieve


class FrameworkTests(unittest.TestCase):

    def setUp(self):
        def boss(eid, model, month, token):
            return dict(encounter=eid, name=str(eid), model=model, month=month, weakness=["fire"],
                        **{k: [token] for k in FACETS})
        self.raw = {
            "schema": 1,
            "profiles": [boss(1, 10, "2020-02", "a"), boss(2, 10, "2020-01", "a"),
                         boss(3, 20, "2020-01", "b"), boss(4, 30, "2020-01", "a"),
                         boss(5, 40, "2020-03", "a")],
            "cases": [{"encounter": i, "team": [i, 20, 30, 40, 50]} for i in range(1, 6)]}

    def test_excludes_same_model_and_future(self):
        profiles, teams = prepare(self.raw)
        ranked, _ = retrieve(profiles, teams, profiles[1], "mechanisms")
        self.assertEqual([r["team"][0] for r in ranked], [4, 3])
        self.assertEqual([r["sources"][0]["encounter"] for r in ranked], [4, 3])
        ranked, _ = retrieve(profiles, teams, profiles[1], prior_only=False)
        self.assertEqual({r["team"][0] for r in ranked}, {3, 4, 5})

    def test_default_matches_weakness_only(self):
        profiles, teams = prepare(self.raw)
        self.assertEqual(retrieve(profiles, teams, profiles[1]),
                         retrieve(profiles, teams, profiles[1], "weakness"))

    def test_dedup_and_equal_encounter_votes(self):
        self.raw["cases"] += [self.raw["cases"][2], {"encounter": 3, "team": [7, 20, 30, 40, 50]}]
        profiles, teams = prepare(self.raw)
        ranked, _ = retrieve(profiles, teams, profiles[1], "weakness")
        self.assertEqual([(r["team"][0], r["score"]) for r in ranked], [(4, 1), (3, .5), (7, .5)])

    def test_empty_missing_semantics(self):
        profiles, _ = prepare(self.raw)
        p = dict(profiles[1], **{k: frozenset() for k in FACETS})
        weight, _, facets = affinity(p, p, "mechanisms")
        self.assertAlmostEqual(weight, .25)
        self.assertTrue(all(v is None for v in facets.values()))

    def test_rejects_invalid_inputs(self):
        self.raw["cases"][0]["team"] = [1, 1, 2, 3, 4]
        with self.assertRaises(ValueError):
            prepare(self.raw)
