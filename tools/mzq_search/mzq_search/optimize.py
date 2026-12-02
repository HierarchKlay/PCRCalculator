"""Budgeted joint party/axis search. The simulator is the sole damage oracle."""

from dataclasses import dataclass
from hashlib import sha256
from itertools import zip_longest
import json
import random
from statistics import mean

from .axis_search import archive_key, initial_axes, neighbors
from .roster import RosterSpace
from .roster_model import guide_children
from .segments import segment_moves


def fingerprint(obj):
    return sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def members(request):
    return tuple(sorted(p["unitId"] for p in request["PlayerList"]))


@dataclass
class Entry:
    label: str
    request: dict
    damage: int
    signature: tuple
    end: int


def spread(entries, n):
    """Keep the damage leader plus distinct observed battle patterns when budget allows."""
    rank = sorted(entries, key=lambda e: -e.damage)
    selected, signatures = [], set()
    for e in rank:
        if e.signature not in signatures:
            selected.append(e)
            signatures.add(e.signature)
        if len(selected) == n:
            return selected
    used = {id(e) for e in selected}
    return (selected + [e for e in rank if id(e) not in used])[:n]


def interleave(groups):
    return [item for row in zip_longest(*groups) for item in row if item is not None]


def brief(result):
    return result["OnceResult"]["currentDamage"], result["BattleFrames"]


def optimize(
    base,
    mode,
    simulator,
    *,
    pool=None,
    locked=(),
    excluded=(),
    swaps=1,
    teams=10,
    width=4,
    rounds=4,
    moves=16,
    search_seed=20261202,
    cohorts=(),
    genesis=False,
    confirm=3,
    holdout=16,
    checkpoint=lambda **files: None,
):
    """Freeze before validation. For cold modes incoming UB decisions are discarded."""
    if mode not in ("improve", "construct", "neighbors", "pool"):
        raise ValueError("unsupported search mode")
    if not isinstance(base, dict):
        raise ValueError("supply a single battle request as the environment template")
    if mode != "pool" and (len(base.get("PlayerList") or []) != 5 or len(set(members(base))) != 5):
        raise ValueError("this mode requires exactly five distinct player entries")
    if mode == "improve" and genesis:
        raise ValueError("genesis applies only to cold modes")
    if genesis:
        from .genesis import genesis_moves
    if any(type(v) is not int or v < 1 for v in (teams, width, rounds, moves, confirm, holdout)):
        raise ValueError("search sizes, confirm and holdout must be positive integers")
    outer = mode in ("pool", "neighbors")
    if not outer and (pool is not None or locked or excluded or cohorts):
        raise ValueError("pool and roster constraints apply only to neighbors or pool mode")
    space = None
    if outer:
        if not isinstance(pool, list) or not pool:
            raise ValueError("supply an array of fully specified player templates in --pool")
        reference = members(base) if mode == "neighbors" else ()
        space = RosterSpace(pool, reference, locked, excluded, swaps if reference else None, search_seed)
    finalists = max(2, width)
    cap = simulator.budget - 2 * holdout - finalists * confirm
    minimum = 8 if mode == "improve" else (16 if outer else 10)
    if cap < minimum:
        raise ValueError(
            f"budget must allow at least {minimum} search calls after reserving confirmation and holdout"
        )
    seeds = random.Random(search_seed).sample(range(1, 2**31 - 1), 1 + confirm + holdout)
    discovery, confirm_seeds, holdout_seeds = seeds[0], seeds[1 : 1 + confirm], seeds[1 + confirm :]
    entries, seen, team_best, stages = [], {}, {}, []

    def screen(candidates, quota=None):
        room = cap - simulator.used
        if quota is not None:
            room = min(room, quota)
        pending = {}
        for label, req in candidates:
            if len(pending) >= room:
                break
            key = fingerprint(req)
            if key not in seen and key not in pending:
                pending[key] = (label, req)
        results = simulator.many([(q, discovery) for _, q in pending.values()]) if pending else []
        added = []
        for (key, (label, req)), r in zip(pending.items(), results):
            damage, end = brief(r)
            sig = (end // 120, archive_key(r))
            e = Entry(label, req, damage, sig, end)
            entries.append(e)
            added.append(e)
            seen[key] = e
            roster = members(req)
            if roster not in team_best or damage > team_best[roster].damage:
                team_best[roster] = e
        return added

    def seed_parties(rosters):
        # Only the first (symmetric) policy is safe before resolving engine lane order.
        templates = [space.request(base, r) if outer else base for r in rosters]
        initial = [initial_axes(q, 1)[0] for q in templates]
        runs = simulator.many([(q, discovery) for _, q in initial])
        groups = []
        for (_, q), result in zip(initial, runs):
            ordered = [p["unitId"] for p in result["PlayerList"]]
            gear = {p["unitId"]: p for p in q["PlayerList"]}
            q = dict(q, PlayerList=[gear[i] for i in ordered])
            groups.append(initial_axes(q, 3 if outer else 9))
        # First neutral probe also serves as the cold comparator on the first team.
        tested = screen(interleave(groups))
        if outer:
            # Give early wipe-outs one event-driven repair before their roster can be eliminated.
            # Worst-case two extra battles per roster, already covered by the per-team allocation.
            horizon = (base.get("BattleTime") or 90) * 60 - 1
            weak = [team_best[r] for r in rosters if r in team_best and team_best[r].end < horizon]
            weak = weak[: max(0, (cap - simulator.used) // 2)]
            for start in range(0, len(weak), 4):
                batch = weak[start : start + 4]
                details = simulator.many([(e.request, discovery) for e in batch], detailed=True)
                repairs = []
                for e, result in zip(batch, details):
                    if archive_key(result)[0] is not None:
                        repairs.extend(neighbors(e.request, result, limit=1))
                tested.extend(screen(repairs))
        return tested

    if mode == "improve":
        baseline = screen([("input-axis", base)])[0]
    elif not outer:
        baseline = seed_parties([members(base)])[0]
    else:
        count = min(teams, space.count, max(1, cap // 10))
        n_init = min(count, max(1, (count * 2 + 2) // 3))
        rosters = space.initial(n_init, cohorts=cohorts)
        baseline = seed_parties(rosters)[0]
        parents = space.diverse_best([(k, v.damage) for k, v in team_best.items()], width)
        seats = count - len(rosters)
        pool_of_swaps = space.expand(parents, max(0, seats * 12), seen=rosters)
        extra = guide_children([(r, e.damage) for r, e in team_best.items()], pool_of_swaps, seats)
        if len(extra) < seats:
            chosen = set(rosters).union(extra)
            extra.extend(r for r in space.initial(count, cohorts=cohorts) if r not in chosen)
            extra = extra[:seats]
        if extra:
            seed_parties(extra)
    stages.append(
        {
            "stage": "initial",
            "teams": len(team_best),
            "entries": len(entries),
            "used": simulator.used,
            "best_damage": max(e.damage for e in entries),
        }
    )
    checkpoint(baseline=[baseline.request])

    expansions = {}
    for generation in range(rounds):
        remaining = cap - simulator.used
        if remaining < 2:
            break
        eligible = [e for e in entries if expansions.get(id(e), 0) <= generation // 2]
        if not eligible:
            break
        if outer:
            ranked = sorted(eligible, key=lambda e: -e.damage)
            by_team = {}
            for e in ranked:
                by_team.setdefault(members(e.request), e)
            roster_order = space.diverse_best([(r, e.damage) for r, e in by_team.items()], width)
            parents = [by_team[r] for r in roster_order]
        else:
            parents = spread(eligible, width)
        # Share calls across generations; every requested parent gets at least one child.
        allowance = max(2, remaining // (rounds - generation))
        parents = parents[: max(1, allowance // 2)]
        results = simulator.many([(e.request, discovery) for e in parents], detailed=True)
        groups, traces = [], []
        for e, r in zip(parents, results):
            victim, _, _ = archive_key(r)
            traces.append(
                dict(
                    team=members(e.request),
                    label=e.label,
                    damage=e.damage,
                    end=e.end,
                    first_fatal_unit=victim,
                    parent_sha256=fingerprint(e.request),
                )
            )
            expansions[id(e)] = expansions.get(id(e), 0) + 1
            single = neighbors(e.request, r, limit=moves, generation=generation)
            blocks = segment_moves(e.request, r, limit=max(1, moves // 4), generation=generation)
            # Preserve targeted repairs at the head; reserve room for multi-UB windows.
            variants = (single[:2] + interleave((single[2:], blocks)))[:moves]
            if genesis:
                policies = genesis_moves(e.request, r, limit=moves, generation=generation)
                variants = interleave((policies, variants))[:moves]
            groups.append(variants)
        new = screen(interleave(groups), min(cap - simulator.used, max(1, allowance - len(parents))))
        stages.append(
            {
                "stage": "axis",
                "generation": generation + 1,
                "parents": len(parents),
                "traces": traces,
                "new": len(new),
                "best_damage": max(e.damage for e in entries),
                "used": simulator.used,
            }
        )

    # The ranking target is expected whole-battle damage; archive diversity only guides exploration.
    qualifying = [baseline] + [e for e in spread(entries, finalists) if e is not baseline][
        : finalists - 1
    ]
    confirm_trials = simulator.many([(e.request, s) for e in qualifying for s in confirm_seeds])
    means = [
        mean(brief(r)[0] for r in confirm_trials[i : i + confirm])
        for i in range(0, len(confirm_trials), confirm)
    ]
    best = qualifying[max(range(len(means)), key=means.__getitem__)]
    checkpoint(frozen=[best.request])
    validation = simulator.many([(e.request, s) for s in holdout_seeds for e in (baseline, best)])
    horizon = int(base.get("BattleTime") or 90) * 60 - 1
    paired = []
    for i, seed in enumerate(holdout_seeds):
        (bd, be), (wd, we) = map(brief, validation[2 * i : 2 * i + 2])
        paired.append(
            dict(seed=seed, baseline=bd, winner=wd, delta=wd - bd, baseline_end=be, winner_end=we)
        )
    return {
        "mode": mode,
        "status": "complete",
        "budget": simulator.budget,
        "simulations": simulator.used,
        "discovery_seed": discovery,
        "confirm_seeds": confirm_seeds,
        "feasible_teams": space.count if outer else 1,
        "screened_teams": len(team_best),
        "screened_policies": len(entries),
        "stages": stages,
        "baseline_label": baseline.label,
        "baseline_team": members(baseline.request),
        "winner_label": best.label,
        "winner_team": members(best.request),
        "frozen_sha256": fingerprint(best.request),
        "shortlist": [
            dict(
                label=e.label,
                team=members(e.request),
                sha256=fingerprint(e.request),
                discovery=e.damage,
                confirmation=m,
            )
            for e, m in zip(qualifying, means)
        ],
        "teams": [dict(team=r, best_discovery=e.damage, label=e.label) for r, e in team_best.items()],
        "holdout": {
            "baseline_mean": mean(x["baseline"] for x in paired),
            "winner_mean": mean(x["winner"] for x in paired),
            "delta_mean": mean(x["delta"] for x in paired),
            "wins": sum(x["delta"] > 0 for x in paired),
            "full_baseline": sum(x["baseline_end"] >= horizon for x in paired),
            "full_winner": sum(x["winner_end"] >= horizon for x in paired),
            "paired": paired,
        },
    }
