"""Trace-driven UB neighborhoods for a fixed party. All frame values count elapsed frames."""

from collections import defaultdict
from copy import deepcopy
from itertools import zip_longest
from random import Random
from statistics import median


def _clear_controls(request):
    # These are mutually exclusive controller representations in the MZQ server.
    request.update(
        IsAutoMode=False,
        IsSetMode=False,
        IsSemanMode=False,
        UseSequenceUB=False,
        SetToggles=[False] * 5,
        UBExecTimeList=[[] for _ in range(6)],
    )
    for key in ("SemanUBExecTimeList", "EventControls", "SemanUBSequenceData"):
        request.pop(key, None)


def initial_axes(request, limit=8):
    """Start a fresh party on several playable SET/AUTO policies without reading its axis."""
    if len(request["PlayerList"]) != 5:
        raise ValueError("Timeline search requires five player lanes")
    masks = [("all-set", False, 31), ("auto", True, 0)]
    masks += [(f"auto-unset-{lane + 1}", True, 31 ^ (1 << lane)) for lane in range(5)]
    masks += [("front-back-set", True, 17), ("alternating-set", True, 21)]
    result = []
    for label, auto, mask in masks[: max(0, limit)]:
        q = deepcopy(request)
        _clear_controls(q)
        q["IsAutoMode"] = auto
        q["SetToggles"] = [bool(mask & (1 << i)) for i in range(5)]
        result.append((label, q))
    return result


def _first_fatal(response):
    units = {u["unitId"] for u in response.get("PlayerList") or []}
    return min(
        (
            e
            for e in (response.get("Stats") or {}).get("HitTraceEvents") or []
            if e.get("TargetUnitId") in units and e.get("RemainingHp", 1) <= 0
        ),
        key=lambda e: e["Frame"],
        default=None,
    )


def archive_key(response):
    """A small behavioral fingerprint for keeping distinct search starts."""
    death = _first_fatal(response)
    casts = (response.get("Stats") or {}).get("UBTime") or []
    return (
        (death or {}).get("TargetUnitId"),
        (death or {}).get("Frame", 0) // 120,
        tuple(len(row) for row in casts[:5]),
    )


def _active_rows(request, response):
    """Freeze dynamic casts for editing, retaining queued post-wipe inputs on manual lanes."""
    observed = (response.get("Stats") or {}).get("UBTime") or []
    source = request.get("UBExecTimeList") or []
    source = [sorted(lane or []) for lane in source] + [[] for _ in range(6)]
    toggles = request.get("SetToggles") or [False] * 5
    global_control = any(
        request.get(k)
        for k in ("IsSetMode", "IsAutoMode", "IsSemanMode", "UseSequenceUB", "EventControls")
    )
    rows = []
    end = response.get("BattleFrames", 0)
    players = response.get("PlayerList") or request["PlayerList"]
    fall = {}
    hits = (response.get("Stats") or {}).get("HitTraceEvents") or []
    for hit in hits:
        uid = hit.get("TargetUnitId")
        if hit.get("RemainingHp", 1) <= 0:
            fall.setdefault(uid, hit["Frame"])
        elif uid in fall and hit["Frame"] > fall[uid]:
            del fall[uid]  # The unit was hit alive again after the apparent knockout.
    for lane in range(5):
        if global_control or (lane < len(toggles) and toggles[lane]):
            actual = list(observed[lane]) if lane < len(observed) else []
            cutoff = fall.get(players[lane]["unitId"], end)
            if actual and actual[-1] > cutoff:
                cutoff = end
            rows.append(actual + [t for t in source[lane] if t > cutoff])
        else:
            rows.append(list(source[lane]))
    # The automatic/enemy sixth lane may encode same-frame precedence. Keep it intact.
    return rows + [list(source[5])]


def _covering_effect(e, victim, attacker):
    target, name = e["TargetUnitId"], e.get("BuffParamKindName", "")
    if target == attacker and not e.get("IsBuff"):
        return name in ("ATK", "MAGIC_STR", "PHYSICAL_CRITICAL", "MAGIC_CRITICAL")
    if target == victim and e.get("IsBuff"):
        return (
            name in ("DEF", "MGC_DEF", "MAGIC_DEF", "HP_RECOVERY_RATE", "MAX_HP")
            or "BARRIER" in name
            or "DAMAGE_CUT" in name
        )
    return False


def _trace_moves(response, rows):
    """Infer action delivery times from other executions of the same caster and skill."""
    stats = response.get("Stats") or {}
    players = [u["unitId"] for u in response.get("PlayerList") or []]
    death = _first_fatal(response)
    fatal = (death or {}).get("Frame")
    acts = defaultdict(list)
    for event in stats.get("SkillExecEvents") or []:
        if event["UnitId"] in players:
            acts[event["UnitId"], event["SkillId"]].append(event)
    effects = defaultdict(list)
    for e in stats.get("BuffDebuffEvents") or []:
        defensive = bool(death and _covering_effect(e, death["TargetUnitId"], death["SourceUnitId"]))
        effects[e["SourceUnitId"], e["SkillId"]].append(
            (e["StartFrame"], e["EndFrame"] - e["StartFrame"], defensive)
        )
    for e in stats.get("HitTraceEvents") or []:
        if e.get("SourceUnitId") in players and e.get("Damage", 0) > 0:
            effects[e["SourceUnitId"], e["SkillId"]].append((e["Frame"], 0, False))

    rescue, delivery = [], []
    actual = stats.get("UBTime") or []
    for (uid, skill), casts in acts.items():
        lane = players.index(uid)
        # An incomplete action shows no future effects. Infer those timings from complete ones.
        seen_offsets = {}
        for start, duration, defensive in effects[uid, skill]:
            owning = [a for a in casts if a["StartFrame"] <= start <= a["EndFrame"]]
            if owning:
                offset = start - max(a["StartFrame"] for a in owning)
                k = offset, defensive
                seen_offsets[k] = max(duration, seen_offsets.get(k, 0))
        if lane >= len(actual):
            continue
        for a in casts:
            ub_frame = a["EndFrame"]
            if not any(int(t) == ub_frame for t in actual[lane]):
                continue
            # For a queued press use the last preceding gate. Future inputs always survive.
            indices = [i for i, t in enumerate(rows[lane]) if int(t) <= ub_frame]
            if not indices:
                continue
            idx = indices[-1]
            for (delay, protective), duration in seen_offsets.items():
                delivery_frame = a["StartFrame"] + delay
                if delivery_frame < ub_frame or not delay:
                    continue
                delta = delivery_frame - ub_frame
                move = (lane, idx, delivery_frame + 1)
                if protective and delivery_frame < fatal <= delivery_frame + duration:
                    rescue.append((delta, -(delivery_frame + duration), move))
                delivery.append((delta, move))
    return [m for _, _, m in sorted(rescue)], [m for _, m in sorted(delivery)]


def _ready_frames(stats, lane, uid):
    rows = stats.get("SkillReadyCrossingFrames") or []
    crossings = set(rows[lane] if lane < len(rows) else [])
    crossings.update(
        e["Frame"]
        for e in stats.get("TpChangeEvents") or []
        if e.get("TargetUnitId") == uid and e.get("CrossedReady")
    )
    return sorted(crossings)


def neighbors(request, response, limit=24, generation=0):
    """Propose ranked candidate requests from a single actual replay, without running the engine.

    A manual queue retains future throws after a wipe. A SET/AUTO parent is materialized
    from its casts. A separate suffix repair extrapolates a dynamic policy beyond death.
    """
    if limit <= 0:
        return []
    rows = _active_rows(request, response)
    horizon = int(request.get("BattleTime") or 90) * 60
    end = response["BattleFrames"]
    stats = response.get("Stats") or {}
    players = [u["unitId"] for u in response.get("PlayerList") or request["PlayerList"]]
    if len(players) != 5:
        raise ValueError("Expected a replay with five ordered player lanes")
    units = {u["unitId"]: u for u in request["PlayerList"]}
    if len(units) != 5 or set(players) != units.keys():
        raise ValueError("Replay roster differs from input party")
    rng = Random(7919 * generation + 23)
    rescue, release = _trace_moves(response, rows)
    buckets = defaultdict(list)

    def shift(label, lane, index, desired, bucket):
        old = rows[lane][index]
        # Preserve in-lane ordering, including same-frame ordinal suffixes of other casts.
        if not 0 <= desired < horizon or int(old) == int(desired):
            return
        if index and rows[lane][index - 1] >= desired:
            return
        if index + 1 < len(rows[lane]) and rows[lane][index + 1] <= desired:
            return
        buckets[bucket].append((label, ((lane, index, desired),)))

    for lane, idx, when in rescue:
        shift("cover-lethal-hit", lane, idx, when, "rescue")
    # Move an earlier UB when its owner's protection expires narrowly before the fatal hit.
    # The shift is a hypothesis about action timing; the simulator decides if it holds.
    death = _first_fatal(response)
    if death:
        for e in stats.get("BuffDebuffEvents") or []:
            if e["SourceUnitId"] not in players:
                continue
            gap = death["Frame"] - e["EndFrame"]
            if not 0 < gap <= 180 or not _covering_effect(
                e, death["TargetUnitId"], death["SourceUnitId"]
            ):
                continue
            lane = players.index(e["SourceUnitId"])
            prior = [i for i, t in enumerate(rows[lane]) if t <= e["StartFrame"]]
            for i in prior[-2:][::-1]:
                shift("extend-protection", lane, i, int(rows[lane][i]) + gap + 1, "rescue")
    for lane, idx, when in release:
        shift("finish-skill", lane, idx, when, "delivery")

    anchor = death["Frame"] if death else horizon
    ready = [_ready_frames(stats, lane, uid) for lane, uid in enumerate(players)]

    def frames_from_anchor(spec):
        return abs(rows[spec[0]][spec[1]] - anchor)

    defense_frames = {
        e["Frame"] for key in ("BossDefEvents", "BossMagicDefEvents") for e in stats.get(key) or []
    }
    for lane, times in enumerate(rows[:5]):
        for i, t in enumerate(times):
            if int(t) > end:
                continue
            # A TP crossing or a defense/buff delivery often marks a discontinuity.
            landmarks = defense_frames.union(ready[lane])
            local = [v for v in landmarks if 2 <= abs(v - t) <= 180]
            for when in sorted(local, key=lambda v: abs(v - t))[:2]:
                shift("event-boundary", lane, i, when + 1, "events")
            for delta in (-60, 60, -18, 18, -150, 150):
                shift("shift-cast", lane, i, int(t) + delta, "broad")
            buckets["drop"].append(("drop-cast", ((lane, i, None),)))
        for frame in ready[lane]:
            if 0 <= frame < horizon and all(abs(frame - t) > 2 for t in times):
                buckets["insert"].append(("insert-at-tp", ((lane, None, frame),)))
    adjacent = sorted(
        (t, lane, i) for lane, ts in enumerate(rows[:5]) for i, t in enumerate(ts) if t <= end
    )
    for (t1, l1, i1), (t2, l2, i2) in zip(adjacent, adjacent[1:]):
        if l1 == l2 or not 0 <= t2 - t1 <= 60:
            continue
        # Equal encoded timestamps are simultaneous, not ordered. Make the inverse explicit.
        left, right = (t1, t2) if t1 != t2 else (t1, round(t1 + 0.001, 3))
        if i1 + 1 < len(rows[l1]) and right >= rows[l1][i1 + 1]:
            continue
        if i2 and left <= rows[l2][i2 - 1]:
            continue
        buckets["order"].append(("swap-order", ((l1, i1, right), (l2, i2, left))))
    for label in ("delivery", "events", "broad", "drop", "insert", "order"):
        rng.shuffle(buckets[label])
        if death and label in ("broad", "drop", "events"):
            buckets[label].sort(key=lambda p: frames_from_anchor(p[1][0]) // 180)
    # Only extend a lane that could not finish its fight and has no queued future.
    # MZQ's HTTP guild mode retries inputs for 9999 frames; repeated equal gates
    # therefore offer later UBs as TP becomes available without guessing a period.
    deaths_by_unit = {}
    for hit in stats.get("HitTraceEvents") or []:
        if hit.get("RemainingHp", 1) <= 0:
            uid = hit.get("TargetUnitId")
            deaths_by_unit[uid] = min(deaths_by_unit.get(uid, end), hit["Frame"])
    resume = []
    for lane, ts in enumerate(rows[:5]):
        cutoff = deaths_by_unit.get(players[lane], end)
        if cutoff >= horizon - 1 or (ts and ts[-1] > cutoff):
            continue
        start = cutoff + 1
        steps = min(64, horizon - start)
        resume.extend((lane, None, start) for _ in range(steps))
        gaps = [int(b - a) for a, b in zip(ts, ts[1:]) if b - a >= 60]
        if gaps:
            gap = max(60, round(median(gaps)))
            periodic = tuple((lane, None, f) for f in range(max(start, int(ts[-1]) + gap), horizon, gap))
            if periodic:
                buckets["suffix"].append(("extend-truncated-lane", periodic))
    if resume:
        resume = tuple(resume)
        buckets["suffix"].insert(0, ("resume-after-wipe", resume))
        # A constructive axis only has the observed prefix: a repair and a playable
        # continuation must be tested together if the first edit prevents the wipe.
        if buckets["rescue"]:
            name, edits = buckets["rescue"][0]
            buckets["rescue"].insert(1, (name + "-and-resume", edits + resume))
    order = ["delivery", "events", "insert", "order", "broad", "drop", "suffix"]
    # Test inferred causal repairs first, then sample every operator family in round robin.
    picks = list(buckets["rescue"])
    for group in zip_longest(*(buckets[k] for k in order)):
        picks.extend(x for x in group if x)
    seen = {tuple(tuple(row) for row in rows)}
    proposals = []
    for label, edits in picks:
        changed = [list(ts) for ts in rows]
        for lane, idx, new in edits:
            if idx is None:
                changed[lane].append(new)
            elif new is None:
                changed[lane].pop(idx)
            else:
                changed[lane][idx] = new
        for lane in {lane for lane, idx, _ in edits if idx is None}:
            changed[lane].sort()
        signature = tuple(tuple(ts) for ts in changed)
        if signature in seen:
            continue
        seen.add(signature)
        q = deepcopy(request)
        _clear_controls(q)
        q["PlayerList"] = [deepcopy(units[uid]) for uid in players]
        q["UBExecTimeList"] = changed
        proposals.append((f"{label}-{len(proposals) + 1}", q))
        if len(proposals) == limit:
            break
    return proposals
