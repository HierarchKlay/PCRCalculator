"""Construct an axis by delaying selected UBs, leaving later TP spends reactive."""

from collections import defaultdict
from copy import deepcopy
from itertools import zip_longest
from random import Random
from statistics import median

from .axis_search import _active_rows, _clear_controls, _first_fatal, _ready_frames, _trace_moves


def _enemy_pauses(stats, ids, death):
    """Find enemy supports that repeatedly buff the lethal attacker and then go quiet."""
    if not death:
        return []
    times = defaultdict(set)
    for e in stats.get("BuffDebuffEvents") or []:
        if (
            e["IsBuff"]
            and e["TargetUnitId"] == death["SourceUnitId"]
            and e["SourceUnitId"] not in ids
            and e["SourceUnitId"] != e["TargetUnitId"]
        ):
            times[e["SourceUnitId"]].add(e["StartFrame"])
    pauses = set()
    for frames in times.values():
        frames = sorted(frames)
        periods = [b - a for a, b in zip(frames, frames[1:])]
        if len(periods) < 3:
            continue
        cadence = median(periods)
        pauses.update(
            (a, b) for a, b in zip(frames, frames[1:]) if b - a >= 2.5 * cadence and b <= death["Frame"]
        )
    return sorted(pauses, key=lambda pair: -pair[1])


def _with_gates(request, response, players, rows, edits, horizon):
    """Keep other SET lanes reactive. A manual lane resumes first-available casting after its gate."""
    q = deepcopy(request)
    _clear_controls(q)
    by_id = {u["unitId"]: u for u in request["PlayerList"]}
    q["PlayerList"] = [deepcopy(by_id[uid]) for uid in players]
    toggles = request.get("SetToggles") or [False] * 5
    q["SetToggles"] = [bool(request.get("IsSetMode") or flag) for flag in toggles]
    q["UBExecTimeList"] = [list(ts) for ts in rows]
    for lane, active in enumerate(q["SetToggles"]):
        if active:
            q["UBExecTimeList"][lane] = []
    actual = response["Stats"]["UBTime"]
    for lane, index, new in edits:
        q["SetToggles"][lane] = False
        # Pure equal-time copies have no dependencies between them. Keep an explicit
        # gate for the changed cast, then permit up to 64 ready casts in the suffix.
        release = int(new) + 1
        q["UBExecTimeList"][lane] = list(actual[lane][:index]) + [new]
        q["UBExecTimeList"][lane].extend([release] * min(64, horizon - release))
    return q


def genesis_moves(request, response, limit=32, generation=0):
    """Rank event-anchored delayed-SET, two-lane synchronization and pressure-control rollouts.

    Read only the current trajectory. Every candidate has a playable continuation if
    an earlier edit changes TP, summons, or survival. These moves intentionally
    replace the chosen lane's unseen suffix, so they are intended for cold scenarios.
    """
    if limit <= 0:
        return []
    stats = response.get("Stats") or {}
    actual = stats.get("UBTime") or []
    if len(actual) < 5:
        return []
    players = [p["unitId"] for p in response["PlayerList"]]
    if len(players) != 5 or set(players) != {p["unitId"] for p in request["PlayerList"]}:
        raise ValueError("Expected identical five-unit party in replay")
    horizon = int(request.get("BattleTime") or 90) * 60
    death = _first_fatal(response)
    anchor = death["Frame"] if death else horizon - 1
    rows = _active_rows(request, response)
    acts = defaultdict(list)
    for e in stats.get("SkillExecEvents") or []:
        if e["UnitId"] in players and e["EndFrame"] > e["StartFrame"] + 5:
            acts[e["UnitId"]].append(e)
    ready = [_ready_frames(stats, lane, uid) for lane, uid in enumerate(players)]
    groups = defaultdict(list)

    def offer(kind, edits):
        for lane, i, new in edits:
            if not 0 <= new < horizon or i and new <= actual[lane][i - 1]:
                return
        groups[kind].append(tuple(edits))

    # A canceled delivery may itself control enemy pressure. Keep dynamic suffixes
    # while testing placing this UB immediately after the learned action effect.
    rescue, delivery = _trace_moves(response, actual)
    for move in rescue:
        offer("cover", [move])
    for move in delivery:
        offer("deliver", [move])
    # If an enemy buff stopped arriving for multiple ordinary cycles, try delaying
    # a UB spent in that lull. The effect and control source are judged in simulation.
    for left, right in _enemy_pauses(stats, players, death):
        for lane, times in enumerate(actual[:5]):
            indexes = [i for i, t in enumerate(times) if left < t < right]
            if not indexes:
                continue
            i = indexes[-1]
            step = max(1, int(right - times[i]))
            for ratio in (0.5, 0.85, 0.25):
                offer("pressure", [(lane, i, int(times[i]) + max(1, round(step * ratio)))])
    all_casts = sorted((int(t), lane, i) for lane, ts in enumerate(actual[:5]) for i, t in enumerate(ts))
    for lane, ts in enumerate(actual[:5]):
        uid = players[lane]
        lengths = [a["EndFrame"] - a["StartFrame"] for a in acts[uid]]
        cycle = int(median(lengths)) if lengths else 60
        for i, old in enumerate(ts):
            when = int(old)
            next_action = sorted(
                {e["EndFrame"] + 1 for e in acts[uid] if when < e["EndFrame"] <= when + 3 * cycle}
            )
            crossings = [t + 1 for t in ready[lane] if when < t < when + 4 * cycle]
            targets = next_action[:2] + [when + cycle, when + 2 * cycle] + crossings[:1]
            kind = "open" if i == 0 else "phase"
            for new in targets:
                offer(kind, [(lane, i, new)])
            # The A and B variants request the same two UBs at the same integer
            # battle frame with opposite fractional execution order.
            peers = [(t, k, j) for t, k, j in all_casts if k != lane and when < t <= when + 3 * cycle]
            if peers:
                t, k, j = peers[0]
                offer("sync", [(lane, i, t), (k, j, t + 0.001)])
                offer("sync", [(lane, i, t + 0.001), (k, j, t)])

    # The same family should reach different lanes and intervals on later generations.
    rng = Random(1307 * generation + 401)
    for kind, variants in groups.items():
        rng.shuffle(variants)
        if kind == "phase":
            variants.sort(key=lambda edits: abs(anchor - actual[edits[0][0]][edits[0][1]]) // 360)
    if not groups:
        return []
    proposals = []
    seen = set()
    for column in zip_longest(
        *(groups[k] for k in ("cover", "pressure", "deliver", "open", "sync", "phase"))
    ):
        for kind, edits in zip(("cover", "pressure", "deliver", "open", "sync", "phase"), column):
            if not edits or edits in seen:
                continue
            seen.add(edits)
            q = _with_gates(request, response, players, rows, edits, horizon)
            proposals.append((f"reactive-{kind}-{len(proposals) + 1}", q))
            if len(proposals) == limit:
                return proposals
    return proposals
