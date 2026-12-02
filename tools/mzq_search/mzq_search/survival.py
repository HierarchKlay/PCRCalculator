"""Find viable cold starts with detailed MZQ traces before optimizing damage."""

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from itertools import zip_longest
import json

from .axis_search import initial_axes, neighbors
from .genesis import genesis_moves
from .trace_intervals import buff_end_exclusive


def _id(q):
    return sha256(
        json.dumps(q, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _overlap(e, frame, battle_end):
    end = buff_end_exclusive(e, battle_end)
    start = e.get("StartFrame")
    return start is not None and end is not None and start <= frame < end


def _matching_offense(e, magic, uid, target):
    name = e.get("BuffParamKindName")
    if e.get("TargetUnitId") == uid and e.get("IsBuff"):
        return name in (
            ("MAGIC_STR", "MAGIC_CRITICAL", "MAGIC_CRITICAL_DAMAGE_RATE")
            if magic
            else ("ATK", "PHYSICAL_CRITICAL", "PHYSICAL_CRITICAL_DAMAGE_RATE")
        )
    if e.get("TargetUnitId") == target and e.get("IsBuff") is False:
        return name in (("MGC_DEF", "MAGIC_DEF") if magic else ("DEF",))
    return False


def _matching_defense(e, magic, player, enemy):
    name = e.get("BuffParamKindName")
    if e.get("TargetUnitId") == enemy and e.get("IsBuff") is False:
        return name in (("MAGIC_STR", "MAGIC_CRITICAL") if magic else ("ATK", "PHYSICAL_CRITICAL"))
    if e.get("TargetUnitId") == player and e.get("IsBuff"):
        return name in (("MGC_DEF", "MAGIC_DEF") if magic else ("DEF",))
    return False


def survival_metrics(request, response):
    """Per-battle evidence. The stock response has no authoritative final player-HP snapshot."""
    stats = response.get("Stats") or {}
    roster = [p["unitId"] for p in response.get("PlayerList") or request["PlayerList"]]
    party = set(roster)
    horizon = int(request.get("BattleTime") or 90) * 60 - 1
    end = response["BattleFrames"]
    result = response.get("Result")
    won = result == 0
    done = won or (result == 2 and end >= horizon)
    hits = stats.get("HitTraceEvents")
    detailed = isinstance(hits, list)
    fatalities, down, revivals = {}, {}, {}
    effects = defaultdict(list)
    for e in stats.get("BuffDebuffEvents") or ():
        if e.get("SourceUnitId") in party:
            effects[e.get("TargetUnitId")].append(e)
    outgoing = protected = incoming = covered = multi = 0
    for e in sorted(hits or (), key=lambda h: h["Frame"]):
        frame, uid, target = e["Frame"], e["SourceUnitId"], e["TargetUnitId"]
        if target in party:
            hp = e.get("RemainingHp")
            if hp is None:
                detailed = False
            elif hp <= 0:
                fatalities.setdefault(target, frame)
                down.setdefault(target, frame)
            elif target in down and frame > down[target]:
                revivals[target] = frame
                del down[target]
        damage = e.get("Damage", 0)
        if damage <= 0:
            continue
        if uid in party and target not in party and e.get("DamageTypeName") in ("ATK", "MGC"):
            outgoing += damage
            magic = e["DamageTypeName"] == "MGC"
            active = {
                (v["SourceUnitId"], v.get("ActionId"), v.get("BuffParamKindName"), v["TargetUnitId"])
                for i in (uid, target)
                for v in effects[i]
                if _matching_offense(v, magic, uid, target) and _overlap(v, frame, end)
            }
            if active:
                covered += damage
                if len(active) >= 2:
                    multi += damage
        elif target in party and uid not in party and e.get("DamageTypeName") in ("ATK", "MGC"):
            incoming += 1
            magic = e["DamageTypeName"] == "MGC"
            if any(
                _matching_defense(v, magic, target, uid) and _overlap(v, frame, end)
                for i in (target, uid)
                for v in effects[i]
            ):
                protected += 1
    # An early LOSE is not a successful no-KO run, even when a death is missing from hit logs.
    all_traced = detailed and bool(hits) and len(party) == 5
    never = False if fatalities or result == 1 else (True if all_traced and done else None)
    alive = (len(party) - len(down)) if all_traced else None
    return {
        "completed": done,
        "boss_killed": won,
        "end_frame": end,
        "horizon": horizon,
        "known_never_down": never,
        "ko_free_finish": bool(never and done),
        "living_at_finish": None,
        "trace_living_at_finish": alive,
        "first_ko_frame": min(fatalities.values(), default=None),
        "first_ko_unit": min(fatalities, key=fatalities.get, default=None),
        "ko_units": sorted(fatalities),
        "observed_revivals": revivals,
        "damage": response["OnceResult"]["currentDamage"],
        "ub_count": sum(map(len, stats.get("UBTime") or [])),
        "covered_damage_share": covered / outgoing if outgoing else None,
        "multi_effect_damage_share": multi / outgoing if outgoing else None,
        "protection_hit_share": protected / incoming if incoming else None,
        "ally_tp_applied": sum(
            max(0, e.get("AppliedDelta", 0))
            for e in stats.get("TpChangeEvents") or ()
            if e.get("SourceUnitId") in party
            and e.get("TargetUnitId") in party
            and e.get("SetEnergyTypeName") == "BY_CHANGE_ENERGY"
        ),
    }


@dataclass
class _Seed:
    label: str
    request: dict
    metrics: dict
    key: str


def _merit(s):
    m = s.metrics
    first = m["first_ko_frame"]
    time = first if first is not None else (m["horizon"] + 1 if m["ko_free_finish"] else 0)
    return (
        m["ko_free_finish"],
        time,
        m["trace_living_at_finish"] or 0,
        m["horizon"] if m["boss_killed"] else m["end_frame"],
    )


def _front(entries):
    """Survival and whole-battle damage are separate objectives. Keep boundary points."""

    def survival_rank(e):
        m = e.metrics
        return (
            _merit(e),
            m["damage"],
            m["multi_effect_damage_share"] or 0,
            m["protection_hit_share"] or 0,
        )

    ranked = sorted(entries, key=survival_rank, reverse=True)
    alive = ranked[0]
    best = max(ranked, key=lambda e: e.metrics["damage"])
    front = []
    dimensions = []
    for entry in ranked:
        point = (*_merit(entry), entry.metrics["damage"])
        if not any(all(a >= b for a, b in zip(old, point)) for old in dimensions):
            dimensions.append(point)
            front.append(entry)
    # In particular a high-damage late knockout gets a second slot beside a safe seed.
    order = [alive, best, *front[1:-1], *ranked]
    unique = {}
    for e in order:
        m = e.metrics
        # Different controller encodings can replay to exactly the same trajectory summary.
        signature = (_merit(e), m["damage"], m["ub_count"], m["first_ko_unit"])
        unique.setdefault(signature, e)
    return list(unique.values())


def _neutral(request):
    q = initial_axes(request, 1)[0][1]
    q["SetToggles"] = [False] * 5
    return q


def _release_after_impact(q, response):
    """Bank TP on one actor, play the natural rotation, then release after an observed effect/impact."""
    stats = response.get("Stats") or {}
    players = [p["unitId"] for p in response["PlayerList"]]
    casts = stats.get("UBTime") or []
    scored = []
    for lane, uid in enumerate(players):
        if lane >= len(casts) or not casts[lane]:
            continue
        first = casts[lane][0]
        effects = {
            e["StartFrame"] for e in stats.get("BuffDebuffEvents") or () if e["SourceUnitId"] == uid
        }
        effects.update(e["EndFrame"] for e in stats.get("SkillExecEvents") or () if e["UnitId"] == uid)
        horizon = int(q.get("BattleTime") or 90) * 60
        targets = sorted(f for f in effects if first < f < min(horizon - 2, first + 300))
        if not targets:
            continue
        rec = deepcopy(q)
        rec["SetToggles"] = [i != lane for i in range(5)]
        gate = targets[0] + 1
        rec["UBExecTimeList"][lane] = [gate] + [gate + 1] * min(64, horizon - gate - 1)
        scored.append((f"bank-tp-{lane + 1}", rec))
    return scored


def survival_starts(request, simulator, seed, budget, *, limit=4, preserve_actions=False):
    """Return ([label, playable request] pairs, JSON diagnostic report).

    Budget counts newly submitted trials. Only the supplied training seed is used.
    Even the reference controller is rebuilt from the player loadout; old timelines
    aren't observed. All candidates are probed with detailed traces so a 90-second
    timeout cannot make an individual KO invisible to the feasibility test.
    """
    if type(budget) is not int or budget < 0 or type(limit) is not int or limit < 1:
        raise ValueError("budget must be nonnegative and limit positive")
    start = simulator.used
    allowance = min(budget, simulator.budget - start)
    archive = {}
    trace_cache = {}
    expansions = defaultdict(int)
    rounds = 0

    def measure(moves):
        jobs = {}
        for label, q in moves:
            if len(jobs) >= allowance - (simulator.used - start):
                break
            key = _id(q)
            if key not in archive:
                jobs.setdefault(key, (label, q))
        for offset in range(0, len(jobs), 4):
            batch = list(jobs.items())[offset : offset + 4]
            observed = simulator.many([(q, seed) for _, (_, q) in batch], detailed=True)
            for (key, (label, q)), r in zip(batch, observed):
                archive[key] = _Seed(label, q, survival_metrics(q, r), key)
                trace_cache[key] = r
            # Retain detailed logs only for likely next-round parents.
            keep = {p.key for p in _front(archive.values())[:3]}
            for key in list(trace_cache):
                if key not in keep:
                    del trace_cache[key]

    if allowance > 0:
        # Obtain the engine's canonical lane order using a symmetric controller. Empty
        # manual lanes are then safe even for new rosters supplied in numeric ID order.
        auto = initial_axes(request, 2)[1][1]
        measure([("auto-probe", auto)])
        r = trace_cache[_id(auto)]
        ordered = [p["unitId"] for p in r["PlayerList"]]
        units = {p["unitId"]: p for p in request["PlayerList"]}
        base = dict(request, PlayerList=[units[uid] for uid in ordered])
        quiet = _neutral(base)
        setq = initial_axes(base, 1)[0][1]
        delayed = _release_after_impact(setq, r)
        # Probe a natural skill rotation, staged UB entrance, and baseline SET.
        measure(
            [("natural-rotation", quiet), *delayed[:1], ("all-set-probe", setq), *delayed[1:3]][
                : max(1, allowance // 5)
            ]
        )
        if preserve_actions and _id(setq) in archive and simulator.used - start < allowance:
            from .action_completion import complete_actions

            trace = trace_cache.get(_id(setq))
            if trace is None:
                trace = simulator.many([(setq, seed)], detailed=True)[0]
            measure(complete_actions(setq, trace, 8))
    while archive and simulator.used - start < allowance:
        ranked = _front(archive.values())
        candidates = [e for e in ranked if expansions[e.key] < 2]
        if not candidates:
            break
        # Alternate survival leader, raw damage leader and middle Pareto tradeoffs.
        parent = candidates[rounds % min(len(candidates), 3)]
        r = trace_cache.get(parent.key)
        if r is None:
            r = simulator.many([(parent.request, seed)], detailed=True)[0]
            if simulator.used - start >= allowance:
                break
        generation = expansions[parent.key]
        expansions[parent.key] += 1
        reactive = genesis_moves(parent.request, r, 24, generation)
        changes = neighbors(parent.request, r, 16, generation)
        moves = [x for pair in zip_longest(reactive, changes) for x in pair if x]
        if preserve_actions:
            from .action_completion import complete_actions

            moves = complete_actions(parent.request, r, 6) + moves
        measure([x for x in moves if _id(x[1]) not in archive][: min(12, max(3, allowance // 5))])
        rounds += 1
    chosen = _front(archive.values())[:limit] if archive else []
    viable = sum(x.metrics["ko_free_finish"] for x in archive.values())
    return [(s.label, s.request) for s in chosen], {
        "seed": seed,
        "budget": budget,
        "simulations": simulator.used - start,
        "candidates": len(archive),
        "feasible_on_search_seed": viable,
        "status": ("observed-ko-free" if viable else "unresolved" if archive else "insufficient-budget"),
        "selected": [{"label": s.label, "sha256": s.key, **s.metrics} for s in chosen],
    }
