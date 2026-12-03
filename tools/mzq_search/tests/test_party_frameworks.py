import copy
import itertools
import random
import unittest
from unittest.mock import patch

from mzq_search.optimize import optimize
from mzq_search.party_frameworks import compose
from mzq_search.roster import RosterSpace
from mzq_search.search_sim import Simulations
from test_optimize import POOL, controller_result, template


def role(name, values, need=1):
    return {"id": name, "min": need, "candidates": [
        {"unit": u, "weight": weight, "evidence": f"example-{name}-{u}"}
        for u, weight in values.items()
    ]}


def catalog(*frameworks):
    return {"schema": 1, "frameworks": list(frameworks)}


class PartyFrameworkTests(unittest.TestCase):
    def test_joint_roles_account_limits_and_partner_constraints(self):
        f = {"id": "qualified", "required_boss_tags": ["several_parts"], "roles": [
            role("two_damage", {1: 3, 2: 7, 3: 6, 7: 100}, 2),
            role("energy", {1: 2, 2: 4}), role("survival", {4: 3}),
            role("amplify", {5: 4, 6: 3}, 0)
        ], "requires_any": [{"unit": 2, "partners": [5]}], "incompatible": [[3, 5]]}
        space = RosterSpace(POOL, [1, 2, 3, 4, 8], locked=[8], excluded=[7], max_swaps=1)
        self.assertEqual(compose(catalog(f), space, 9), [])
        plans = compose(catalog(f), space, 9, boss_tags=["several_parts"])
        best = plans[0]
        self.assertEqual(best["team"], [1, 2, 4, 5, 8])
        self.assertEqual(best["added"], [5])
        self.assertEqual(best["removed"], [3])
        self.assertEqual(best["score"], 21)
        self.assertEqual(best["partners"], [{"unit": 2, "present": [5]}])
        self.assertEqual(best["roles"][1]["providers"][0]["evidence"], "example-energy-2")
        self.assertNotIn(7, {u for row in plans for u in row["team"]})

    def test_exact_top_k_with_overlapping_roles_against_independent_exhaustion(self):
        rng = random.Random(57)
        population = list(range(1, 14))
        for _ in range(10):
            role_specs = [role(f"r{i}", {u: rng.randint(0, 4) for u in population if rng.random() < .55},
                               need=i) for i in (0, 1, 2)]
            f = {"id": "multi", "roles": role_specs, "incompatible": [[4, 6]],
                 "requires_any": [{"unit": 8, "partners": [11, 12]}]}
            ref = [1, 2, 3, 4, 5]
            space = RosterSpace([{"unitId": u} for u in population], ref, locked=[1], excluded=[13], max_swaps=3)
            weights = [{x["unit"]: x["weight"] for x in r["candidates"]} for r in role_specs]
            possible = (set(ref) | {u for w in weights for u in w}) - {13}
            exhaustive = []
            for team in itertools.combinations(sorted(possible), 5):
                ids = set(team)
                if 1 not in ids or len(ids - set(ref)) > 3 or {4, 6} <= ids:
                    continue
                if 8 in ids and ids.isdisjoint({11, 12}):
                    continue
                counts = [sorted((w[u] for u in ids & w.keys()), reverse=True) for w in weights]
                if any(len(vals) < i for i, vals in enumerate(counts)):
                    continue
                score = sum(sum(vals[:max(1, i)]) for i, vals in enumerate(counts))
                strength = sum(max(w.get(u, 0) for w in weights) for u in team)
                exhaustive.append((-score, -strength, len(ids - set(ref)), team))
            expected = [list(row[-1]) for row in sorted(exhaustive)[:13]]
            got = compose(catalog(f), space, 13)
            self.assertEqual([r["team"] for r in got], expected)

    def test_build_gate_is_per_role_and_unknown_build_does_not_supply_it(self):
        f = {"id": "build", "roles": [role("other", {i: 1 for i in range(1, 6)}, 4),
                                      role("conditional", {5: 3, 6: 1})]}
        f["roles"][1]["candidates"][0]["min_build"] = {"rarity": 6, "uniqueEqLv": 15}
        pool = [dict(unitId=u) for u in range(1, 6)]
        self.assertEqual(compose(catalog(f), RosterSpace(pool), 1), [])
        pool[-1].update(rarity=5, uniqueEqLv=20)
        pool.append(dict(unitId=6))
        plans = compose(catalog(f), RosterSpace(pool, locked=[5]), 2)
        self.assertEqual([p["unit"] for p in plans[0]["roles"][1]["providers"]], [6])
        self.assertIn(5, [p["unit"] for p in plans[0]["roles"][0]["providers"]])
        pool[4]["rarity"] = 6
        best = compose(catalog(f), RosterSpace(pool), 1)[0]
        self.assertEqual(best["roles"][1]["providers"][0]["unit"], 5)
        with self.assertRaisesRegex(ValueError, "min_build"):
            f["roles"][1]["candidates"][0]["min_build"] = {"unknown": 1}
            compose(catalog(f), RosterSpace(pool), 2)

    def test_two_templates_interleave_and_deduplicate(self):
        a = {"id": "A", "roles": [role("all", {i: 1 for i in range(1, 8)}, 5)]}
        b = {"id": "B", "roles": [role("all", {i: 1 for i in range(4, 9)}, 5)]}
        space = RosterSpace(POOL)
        plans = compose(catalog(a, b), space, 4)
        self.assertEqual([(r["framework"], r["team"]) for r in plans[:2]],
                         [("A", [1, 2, 3, 4, 5]), ("B", [4, 5, 6, 7, 8])])
        copy_a = copy.deepcopy(a)
        copy_a["id"] = "also-A"
        self.assertEqual(len({tuple(r["team"]) for r in compose(catalog(a, copy_a), space, 4)}), 4)
        self.assertEqual(compose(catalog(a), space, 0), [])
        with self.assertRaisesRegex(ValueError, "duplicate framework"):
            compose(catalog(a, a), space, 2)

    def test_bad_catalog_and_impossible_requirements(self):
        space = RosterSpace(POOL)
        f = {"id": "empty-pool", "roles": [role("anchor", {99: 1})]}
        self.assertEqual(compose(catalog(f), space, 10), [])
        for broken in ({"schema": True}, catalog({"id": "no-roles", "roles": []}),
                       catalog({"id": "bad", "roles": [role("r", {1: -1})]}),
                       catalog({**f, "requires_any": [{"unit": 2, "partners": [2]}]})):
            with self.assertRaises(ValueError):
                compose(broken, space, 2)

    def test_optimizer_runs_real_entry_points_and_retains_reference(self):
        for mode in ("pool", "neighbors"):
            with self.subTest(mode=mode):
                q = template()
                ref = sorted(p["unitId"] for p in q["PlayerList"])
                guided = [1, 2, 3, 4, 8]
                f = {"id": "specific", "roles": [role("five", dict.fromkeys(guided, 1), 5)]}
                sim = Simulations("http://localhost", 100)
                with patch("mzq_search.search_sim._run_batch",
                           side_effect=lambda url, jobs, t: [controller_result(r) for r in jobs]):
                    result = optimize(q, mode, sim, pool=POOL, party_frameworks=catalog(f),
                                      teams=4, rounds=1, width=2, moves=2, confirm=1,
                                      holdout=1, survival_starts=False)
                stage = next(s for s in result["stages"] if s["stage"] == "party-frameworks")
                self.assertIn(guided, [row["team"] for row in stage["tested"]])
                self.assertIn(guided, [list(row["team"]) for row in result["teams"]])
                if mode == "neighbors":
                    self.assertEqual(list(result["baseline_team"]), ref)
                self.assertLessEqual(sim.used, sim.budget)
