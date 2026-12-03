"""Budgeted joint party/axis search. The simulator is the sole damage oracle."""

from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from itertools import zip_longest
import json
import random
from statistics import mean

from .axis_search import archive_key, initial_axes, neighbors
from .party_frameworks import compose
from .duty_feedback import observe_duties, repair_swaps, validate_duties
from .roster import RosterSpace
from .roster_model import guide_children
from .segments import segment_moves
from .expert_starts import expert_starts, validate_model
from .field_deadline import propose as field_deadline_proposals
from .demo_windows import demonstration_blocks, joint_demo_moves
from .refinement import equivalent, freeze_observed, toggle_one
from .role_swaps import critical_roles, guide_composition, guide_swaps
from .survival import survival_metrics, survival_starts as generate_survival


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
    field_trial: dict | None = None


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


class _BudgetSlice:
    """A hard local cap over the parent's counted simulation backend and cache."""

    def __init__(self, parent, budget):
        self.parent = parent
        self.budget = budget
        self.start = parent.used

    @property
    def used(self):
        return self.parent.used - self.start

    def many(self, pairs, detailed=False):
        pairs = list(pairs)
        if self.used + len(pairs) > self.budget:
            raise ValueError("inner search exceeds its reserved budget")
        return self.parent.many(pairs, detailed=detailed)


def _protected_teams(space, mode, initial, leaders, seats):
    if mode == "neighbors":
        return [initial, *(t for t in leaders if t != initial)][:seats]
    return space.diverse_best([(team, e.damage) for team, e in leaders.items()], seats)


def _with_framework_proposals(existing, proposed, limit, protected=None):
    """Keep the feasible reference first; share remaining seats with the normal search."""
    reserved = [protected] if protected is not None else []
    guided = [team for team in proposed if team != protected]
    seats = (limit - len(reserved) + 1) // 2
    return list(dict.fromkeys(reserved + guided[:seats] + existing + guided))[:limit]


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
    genesis=None,
    survival_starts=True,
    preserve_actions=False,
    expert_model=None,
    joint_windows=False,
    field_deadline=False,
    mechanisms=None,
    party_frameworks=None,
    duty_checks=None,
    boss_tags=(),
    cold_polish=True,
    inner_budget=0,
    _proposal_seed=None,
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
    if preserve_actions and (mode == "improve" or not survival_starts):
        raise ValueError("preserve_actions requires a cold mode with survival starts enabled")
    if genesis is None:
        genesis = mode != "improve" and survival_starts
    if mode == "improve" and genesis:
        raise ValueError("genesis applies only to cold modes")
    if genesis:
        from .genesis import genesis_moves
    if any(type(v) is not int or v < 1 for v in (teams, width, rounds, moves, confirm, holdout)):
        raise ValueError("search sizes, confirm and holdout must be positive integers")
    outer = mode in ("pool", "neighbors")
    if type(inner_budget) is not int or inner_budget < 0 or (inner_budget and not outer):
        raise ValueError("inner_budget requires a nonnegative integer and an outer search mode")
    if 0 < inner_budget < 10:
        raise ValueError("inner_budget must allow at least ten cold-start simulations")
    if _proposal_seed is not None and mode not in ("construct", "improve"):
        raise ValueError("a training-only proposal requires a fixed team")
    if joint_windows and expert_model is None:
        raise ValueError("joint_windows requires an expert_model")
    if expert_model is not None:
        if (mode == "improve" and not joint_windows) or (
            mode != "improve" and (not survival_starts or (outer and not inner_budget))
        ):
            raise ValueError(
                "expert_model requires construct or a roster search with inner_budget and survival starts"
            )
        validate_model(expert_model)
    if not outer and (pool is not None or locked or excluded or cohorts or mechanisms is not None):
        raise ValueError("pool and roster constraints apply only to neighbors or pool mode")
    if duty_checks is not None:
        if not outer:
            raise ValueError("duty_checks applies only to neighbors or pool mode")
        validate_duties(duty_checks)
    if party_frameworks is not None and not outer:
        raise ValueError("party_frameworks applies only to neighbors or pool mode")
    if boss_tags and party_frameworks is None:
        raise ValueError("boss_tags requires party_frameworks")
    space = None
    if outer:
        if not isinstance(pool, list) or not pool:
            raise ValueError("supply an array of fully specified player templates in --pool")
        if mechanisms is not None:
            catalog = mechanisms.get("units") if isinstance(mechanisms, dict) else None
            if not isinstance(catalog, dict) or any(str(p["unitId"]) not in catalog for p in pool):
                raise ValueError("mechanism profiles must cover every unit in the supplied pool")
            for player in pool:
                uid = player["unitId"]
                saved = catalog[str(uid)].get("build") or {}
                for key in (
                    "level",
                    "rarity",
                    "rank",
                    "skillLevel",
                    "uniqueEqLv",
                    "uniqueEq2Lv",
                    "uniqueEqPlus",
                    "uniqueEq2Plus",
                ):
                    default = False if key in ("uniqueEqPlus", "uniqueEq2Plus") else None
                    if player.get(key, default) != saved.get(key, default):
                        raise ValueError(
                            f"mechanism profile for unit {uid} differs in {key}; rebuild profiles"
                        )
        reference = members(base) if mode == "neighbors" else ()
        space = RosterSpace(pool, reference, locked, excluded, swaps if reference else None, search_seed)
    deep_slots = 0
    if inner_budget:
        # Reserve an extra discovery battle per child to score its proposed axis on
        # the outer seed, plus independent final comparison seats for every child.
        for slots in range(min(2, teams, space.count), 0, -1):
            minimum_outer = max(16, slots * 10)
            required = (
                minimum_outer
                + slots * (inner_budget + 1)
                + 2 * holdout
                + max(width, 2 + slots) * confirm
            )
            if required <= simulator.budget:
                deep_slots = slots
                break
        if not deep_slots:
            raise ValueError("budget insufficient for the requested protected inner search")
    finalists = max(2 + deep_slots, width)
    root_cap = simulator.budget - 2 * holdout - finalists * confirm
    cap = root_cap - deep_slots * (inner_budget + 1)
    if _proposal_seed is not None:
        cap = simulator.budget  # A child supplies one proposal and spends no held-out seeds.
    minimum = 8 if mode == "improve" else (16 if outer else 10)
    if cap < minimum:
        raise ValueError(
            f"budget must allow at least {minimum} search calls after reserving confirmation and holdout"
        )
    seeds = random.Random(search_seed).sample(range(1, 2**31 - 1), 1 + confirm + holdout)
    discovery, confirm_seeds, holdout_seeds = seeds[0], seeds[1 : 1 + confirm], seeds[1 + confirm :]
    if _proposal_seed is not None:
        discovery = _proposal_seed
    # Keep actual-frame refinement inside the discovery budget, including child calls.
    polish_cap = cap
    polish_reserve = min(600, cap // 4) if mode == "construct" and cold_polish and cap >= 90 else 0
    cap -= polish_reserve
    entries, seen, team_best, stages = [], {}, {}, []
    phase_one = {}
    duty_observations = {}
    duty_repairs = []
    block_index = {}
    promoted = []
    count = 1

    def record(key, label, req, result):
        damage, end = brief(result)
        entry = Entry(label, req, damage, (end // 120, archive_key(result)), end)
        entries.append(entry)
        seen[key] = entry
        roster = members(req)
        if roster not in team_best or damage > team_best[roster].damage:
            team_best[roster] = entry
        return entry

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
        return [record(key, label, req, r) for (key, (label, req)), r in zip(pending.items(), results)]

    initializer = generate_survival
    if mode == "construct" and expert_model is not None:
        initializer = partial(expert_starts, model=expert_model)

    def seed_parties(rosters):
        # Only the first (symmetric) policy is safe before resolving engine lane order.
        templates = [space.request(base, r) if outer else base for r in rosters]
        initial = [initial_axes(q, 1)[0] for q in templates]
        groups = []
        # Event logs can exceed one MB per battle. Inspect them in small batches.
        batch_size = 4 if duty_checks is not None else max(1, len(initial))
        for offset in range(0, len(initial), batch_size):
            batch = initial[offset:offset + batch_size]
            runs = simulator.many([(q, discovery) for _, q in batch], detailed=duty_checks is not None)
            for (_, q), result in zip(batch, runs):
                if duty_checks is not None:
                    team = members(q)
                    duty_observations[team] = dict(
                        team=team, request_sha256=fingerprint(q), damage=brief(result)[0],
                        duties=observe_duties(duty_checks, result, space.units),
                    )
                ordered = [p["unitId"] for p in result["PlayerList"]]
                gear = {p["unitId"]: p for p in q["PlayerList"]}
                q = dict(q, PlayerList=[gear[i] for i in ordered])
                groups.append(initial_axes(q, 3 if outer else 9))
        if survival_starts:
            # Neutral, deterministic baseline for reporting. It is never the sole root by fiat.
            tested = screen([g[0] for g in groups])
            allowance = min(42, max(2, cap // (3 * count))) if outer else min(200, max(2, cap // 4))
            for g in groups:
                team = members(g[0][1])
                candidates, report = initializer(
                    g[0][1],
                    simulator,
                    discovery,
                    max(0, min(allowance, cap - simulator.used - 2)),
                    limit=3 if outer else max(3, width),
                    preserve_actions=preserve_actions,
                )
                phase_one[team] = report
                tested.extend(screen(candidates))
                if candidates:
                    # Even if its trial damage is low, expand the best feasible/recovery seed once.
                    best_start = seen.get(fingerprint(candidates[0][1]))
                    if best_start is not None:
                        promoted.append(best_start)
            return tested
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
        if mechanisms is not None and mode == "pool" and n_init >= 3:
            candidates = space.initial(min(space.count, n_init * 12), cohorts=cohorts)
            guided = guide_composition(candidates, mechanisms, n_init)
            n_free = (n_init + 1) // 2
            rosters = list(dict.fromkeys(rosters[:n_free] + guided + rosters))[:n_init]
            stages.append(
                {"stage": "mechanism-composition", "diversity_seats": n_free, "initial": rosters}
            )
        proposals = []
        if party_frameworks is not None:
            proposals = compose(party_frameworks, space, count, boss_tags=boss_tags)
            guided = [tuple(row["team"]) for row in proposals]
            protected = space.reference if space.reference in rosters else None
            rosters = _with_framework_proposals(rosters, guided, n_init, protected)
        deferred_roster = None
        if duty_checks is not None and len(rosters) == count and count > 1:
            # Small runs may spend every seat in the first batch. Retain the
            # original last choice as the fallback if the probe gives no guidance.
            deferred_roster = rosters[-1]
            rosters = rosters[:-1]
        baseline = seed_parties(rosters)[0]
        parents = space.diverse_best([(k, v.damage) for k, v in team_best.items()], width)
        seats = count - len(rosters)
        if mechanisms is not None and mode == "neighbors" and space.reference in team_best:
            parents = [space.reference] + [t for t in parents if t != space.reference]
        pool_of_swaps = space.expand(parents, max(0, seats * 12), seen=rosters)
        extra = guide_children([(r, e.damage) for r, e in team_best.items()], pool_of_swaps, seats)
        if mechanisms is not None and seats:
            parents_to_trace = parents[: max(0, cap - simulator.used - 4 * seats)]
            traced = simulator.many(
                [(team_best[t].request, discovery) for t in parents_to_trace], detailed=True
            )
            needs = {t: critical_roles(r, mechanisms) for t, r in zip(parents_to_trace, traced)}
            supported = guide_swaps(parents_to_trace, pool_of_swaps, needs, mechanisms, seats)
            slots = (seats + 1) // 2
            extra = list(
                dict.fromkeys(
                    [row["team"] for row in supported[:slots]]
                    + extra
                    + [row["team"] for row in supported]
                )
            )[:seats]
            stages.append(
                {
                    "stage": "mechanism-swaps",
                    "requirements": [{"parent": t, "windows": n} for t, n in needs.items()],
                    "matches": [row for row in supported if row["team"] in extra],
                }
            )
        if len(extra) < seats:
            chosen = set(rosters).union(extra)
            extra.extend(r for r in space.initial(count, cohorts=cohorts) if r not in chosen)
            extra = extra[:seats]
        if proposals and seats:
            initial_set = set(rosters)
            guided = [tuple(row["team"]) for row in proposals if tuple(row["team"]) not in initial_set]
            extra = _with_framework_proposals(extra, guided, seats)
        if deferred_roster is not None:
            extra = list(dict.fromkeys([deferred_roster] + extra))[:seats]
        if duty_checks is not None and seats:
            # Only a failed, applicable observation can reserve a repair seat. Other
            # seats keep their original purpose; every team gets the same SET probe.
            sources = list(dict.fromkeys(parents + rosters))
            if space.reference in sources:
                sources = [space.reference] + [t for t in sources if t != space.reference]
            duty_repairs = repair_swaps(
                duty_checks, duty_observations, sources, space, rosters, (seats + 1) // 2
            )
            extra = list(dict.fromkeys([p["child"] for p in duty_repairs] + extra))[:seats]
        if extra:
            seed_parties(extra)
        if duty_checks is not None:
            for repair in duty_repairs:
                observation = duty_observations[repair["child"]]
                result = next(d for d in observation["duties"] if d["name"] == repair["duty"])
                provider = next((p for p in result["providers"] if p["unit"] == repair["added"]), None)
                repair["child_provider_status"] = provider["status"] if provider else result["status"]
                repair["child_duty_status"] = result["status"]
            status = "proposed"
            if not duty_repairs:
                if not seats:
                    status = "no_expansion_seat"
                elif any(d["status"] == "fail" for t in rosters for d in duty_observations[t]["duties"]):
                    status = "no_feasible_unseen_replacement"
                else:
                    status = "no_observed_failure"
            stages.append(dict(stage="duty-feedback", seed=discovery, policy="all-set", status=status,
                               observations=list(duty_observations.values()), repairs=duty_repairs))
        if party_frameworks is not None:
            stages.append({
                "stage": "party-frameworks",
                "boss_tags": sorted(set(boss_tags)),
                "proposals": len(proposals),
                "tested": [row for row in proposals if tuple(row["team"]) in team_best],
            })
    stages.append(
        {
            "stage": "initial",
            "teams": len(team_best),
            "entries": len(entries),
            "used": simulator.used,
            "best_damage": max(e.damage for e in entries),
        }
    )
    if phase_one:
        stages.append(
            {"stage": "survival-starts", "teams": [{"team": t, **r} for t, r in phase_one.items()]}
        )
    checkpoint(baseline=[baseline.request])
    # A feasible construction start may have lower damage than the final winner.
    # Save it for replay without treating a later KO or missing hit log as feasible.
    safe = [entry for entry in promoted if phase_one[members(entry.request)]["feasible_on_search_seed"]]
    if safe:
        checkpoint(survival_start=[max(safe, key=lambda entry: entry.damage).request])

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
        if generation == 0 and promoted:
            safe_order = sorted(
                promoted,
                key=lambda e: (phase_one[members(e.request)]["feasible_on_search_seed"] > 0, e.damage),
                reverse=True,
            )
            # In fixed-team search allow both high-damage alternatives and the safety leader.
            preferred = safe_order[: max(1, width // 2)] if outer else safe_order[:1]
            parents = (preferred + [e for e in parents if e not in preferred])[:width]
        # Share calls across generations; every requested parent gets at least one child.
        allowance = max(2, remaining // (rounds - generation))
        parents = parents[: max(1, allowance // 2)]
        results = simulator.many([(e.request, discovery) for e in parents], detailed=True)
        groups, traces, field_evidence = [], [], {}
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
            if not genesis:
                mixed = toggle_one(e.request, r)
                if mixed:
                    variants = (variants[:2] + interleave((mixed, variants[2:])))[:moves]
            if genesis:
                policies = genesis_moves(e.request, r, limit=moves, generation=generation)
                variants = interleave((policies, variants))[:moves]
            if joint_windows and not outer and moves >= 3:
                team = members(e.request)
                if team not in block_index:
                    horizon = int(e.request.get("BattleTime") or 90) * 60 - 1
                    block_index[team] = demonstration_blocks(expert_model, team, horizon)
                donors = joint_demo_moves(
                    e.request, r, block_index[team], generation=generation, limit=moves // 3
                )
                # Keep two ordinary choices for every additional learned proposal.
                if donors:
                    combined = []
                    for offset, donor in enumerate(donors):
                        combined.extend(variants[2 * offset : 2 * offset + 2])
                        combined.append(donor)
                    variants = (combined + variants[2 * len(donors) :])[:moves]
            if field_deadline:
                suggestions = field_deadline_proposals(e.request, r, limit=max(1, moves // 4))
                if suggestions:
                    field_moves = []
                    for label, trial, evidence in suggestions:
                        field_moves.append((label, trial))
                        field_evidence.setdefault((label, fingerprint(trial)), dict(
                            parent_sha256=traces[-1]["parent_sha256"], **evidence,
                        ))
                    variants = interleave((field_moves, variants))[:moves]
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

        if field_deadline:
            trials = []
            for entry in new:
                key = fingerprint(entry.request)
                evidence = field_evidence.get((entry.label, key))
                if evidence:
                    entry.field_trial = dict(label=entry.label, damage=entry.damage, sha256=key, **evidence)
                    trials.append(entry.field_trial)
            stages[-1]["field_deadline_trials"] = trials
        if joint_windows and not outer:
            stages[-1]["demonstration_trials"] = [
                {"label": e.label, "damage": e.damage, "sha256": fingerprint(e.request)}
                for e in new if e.label.startswith(("demo-window-", "demo-team-"))
            ]

    if polish_reserve:
        cap = polish_cap
        incumbent = max(entries, key=lambda e: e.damage)
        played = simulator.many([(incumbent.request, discovery)])[0]
        frozen = freeze_observed(incumbent.request, played)
        start = incumbent.request
        matched = False
        if frozen is not None:
            check = simulator.many([(frozen, discovery)])[0]
            matched = equivalent(played, check)
            if matched:
                start = frozen
        allocation = min(polish_reserve, cap - simulator.used - 1)
        if allocation >= 10:
            # Only the newborn axis and its own training seed cross this interface.
            engine = _BudgetSlice(simulator, allocation)
            refined = optimize(
                start,
                "improve",
                engine,
                width=width,
                rounds=max(2, rounds // 2),
                moves=moves,
                survival_starts=False,
                cold_polish=False,
                expert_model=expert_model if joint_windows else None,
                joint_windows=joint_windows,
                field_deadline=field_deadline,
                _proposal_seed=discovery,
            )
            polish_used = engine.used
            screen([("polish/" + refined.label, refined.request)])
            stages.append(
                {
                    "stage": "self-polish",
                    "start": fingerprint(start),
                    "source": fingerprint(incumbent.request),
                    "equivalent_on_training_seed": matched,
                    "before": incumbent.damage,
                    "after": refined.damage,
                    "simulations": polish_used,
                }
            )
            if refined.field_trial:
                stages[-1]["selected_field_deadline"] = refined.field_trial
                seen[fingerprint(refined.request)].field_trial = refined.field_trial
    outer_leader = max(entries, key=lambda e: e.damage)
    if _proposal_seed is not None:
        return outer_leader

    # Holdout seeds are never passed to a child. Each child starts afresh from the
    # selected roster's own neutral SET controller, even when an outer axis exists.
    protected = [baseline, outer_leader]
    if deep_slots:
        cap = root_cap
        excluded_seeds = set(seeds)
        rng = random.Random(f"{search_seed}/protected-construction")
        leaders = dict(sorted(team_best.items(), key=lambda row: -row[1].damage))
        selected = _protected_teams(space, mode, members(baseline.request), leaders, deep_slots)
        pair = next((r for r in duty_repairs
                     if mode == "pool" or r["parent"] == members(baseline.request)), None)
        if pair and deep_slots == 2:
            # The two independent cold constructions share a cap. Confirmation
            # still protects the original outer leader regardless of this choice.
            selected = [pair["parent"], pair["child"]]
        inner_width = min(5, max(2, width))
        inner_moves = max(32, moves)
        inner_rounds = max(8, rounds, (inner_budget - 1) // (inner_width * inner_moves) + 1)
        children = []
        for team in selected:
            seed = rng.randrange(1, 2**31 - 1)
            while seed in excluded_seeds:
                seed = rng.randrange(1, 2**31 - 1)
            excluded_seeds.add(seed)
            child = _BudgetSlice(simulator, inner_budget)
            proposal = optimize(
                space.request(base, team),
                "construct",
                child,
                width=inner_width,
                moves=inner_moves,
                rounds=inner_rounds,
                genesis=genesis,
                survival_starts=survival_starts,
                preserve_actions=preserve_actions,
                expert_model=expert_model,
                joint_windows=joint_windows,
                field_deadline=field_deadline,
                cold_polish=cold_polish,
                _proposal_seed=seed,
            )
            child_calls = child.used
            key = fingerprint(proposal.request)
            label = "inner/" + proposal.label
            rebuilt_checks = None
            if duty_checks is None:
                screen([(label, proposal.request)])
            else:
                # One outer-seed score was already reserved per child. Request
                # its event logs here so even a losing rebuilt axis is auditable.
                response, = simulator.many([(proposal.request, discovery)], detailed=True)
                rebuilt_checks = observe_duties(duty_checks, response, space.units)
                if key not in seen:
                    record(key, label, proposal.request, response)
            protected.append(seen[key])
            children.append(
                dict(
                    team=team,
                    seed=seed,
                    cap=inner_budget,
                    simulations=child_calls,
                    proposal_sha256=key,
                    child_discovery=proposal.damage,
                    outer_discovery=seen[key].damage,
                )
            )
            if rebuilt_checks is not None:
                children[-1]["outer_seed_duties"] = rebuilt_checks
            if proposal.field_trial:
                children[-1]["selected_field_deadline"] = proposal.field_trial
        stages.append(
            dict(
                stage="protected-construction",
                children=children,
                used=simulator.used,
                outer_leader_sha256=fingerprint(outer_leader.request),
                width=inner_width,
                moves=inner_moves,
                rounds=inner_rounds,
            )
        )

    # The ranking target is expected whole-battle damage; archive diversity only guides exploration.
    if deep_slots:
        qualifying = []
        unique = set()
        for e in protected + spread(entries, finalists):
            key = fingerprint(e.request)
            if key not in unique:
                qualifying.append(e)
                unique.add(key)
            if len(qualifying) == finalists:
                break
    else:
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
    horizon = int(base.get("BattleTime") or 90) * 60 - 1
    paired = []
    for offset in range(0, len(holdout_seeds), 2):
        batch = holdout_seeds[offset : offset + 2]
        results = simulator.many(
            [(e.request, s) for s in batch for e in (baseline, best)], detailed=True
        )
        for i, seed in enumerate(batch):
            rb, rw = results[2 * i : 2 * i + 2]
            (bd, be), (wd, we) = map(brief, (rb, rw))
            mb, mw = survival_metrics(baseline.request, rb), survival_metrics(best.request, rw)
            paired.append(
                dict(
                    seed=seed,
                    baseline=bd,
                    winner=wd,
                    delta=wd - bd,
                    baseline_end=be,
                    winner_end=we,
                    baseline_ko_free=mb["known_never_down"],
                    winner_ko_free=mw["known_never_down"],
                    baseline_first_ko=mb["first_ko_frame"],
                    winner_first_ko=mw["first_ko_frame"],
                    baseline_ub_count=mb["ub_count"],
                    winner_ub_count=mw["ub_count"],
                    baseline_trace_living=mb["trace_living_at_finish"],
                    winner_trace_living=mw["trace_living_at_finish"],
                    baseline_covered_damage_share=mb["covered_damage_share"],
                    winner_covered_damage_share=mw["covered_damage_share"],
                    baseline_multi_effect_damage_share=mb["multi_effect_damage_share"],
                    winner_multi_effect_damage_share=mw["multi_effect_damage_share"],
                    baseline_ally_tp_applied=mb["ally_tp_applied"],
                    winner_ally_tp_applied=mw["ally_tp_applied"],
                )
            )
            if duty_checks is not None:
                paired[-1]["baseline_duties"] = observe_duties(duty_checks, rb, space.units)
                paired[-1]["winner_duties"] = observe_duties(duty_checks, rw, space.units)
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
            "baseline_known_no_ko": sum(x["baseline_ko_free"] is True for x in paired),
            "winner_known_no_ko": sum(x["winner_ko_free"] is True for x in paired),
            "winner_unknown_ko_status": sum(x["winner_ko_free"] is None for x in paired),
            "paired": paired,
        },
    }
