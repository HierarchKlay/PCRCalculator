"""Joint moves for consecutive UB groups around an observed battle event."""

from collections import defaultdict
from copy import deepcopy

from .axis_search import _active_rows, _clear_controls, _first_fatal, _ready_frames


def segment_moves(request, response, limit=6, generation=0):
    """Translate a window together or rebuild it on local TP and combat boundaries."""
    if limit <= 0:
        return []
    players = [p["unitId"] for p in response["PlayerList"]]
    units = {p["unitId"]: p for p in request["PlayerList"]}
    if len(players) != 5 or len(units) != 5 or set(players) != units.keys():
        raise ValueError("replay must identify the five input players")
    rows = _active_rows(request, response)
    horizon = (request.get("BattleTime") or 90) * 60
    end = response["BattleFrames"]
    casts = defaultdict(list)
    for lane, row in enumerate(rows[:5]):
        for i, t in enumerate(row):
            if int(t) <= end:
                casts[int(t)].append((lane, i))
    frames = sorted(casts)
    if not frames or sum(map(len, casts.values())) < 2:
        return []

    stats = response.get("Stats") or {}
    ready = [_ready_frames(stats, i, uid) for i, uid in enumerate(players)]
    edges = {e["Frame"] + 1 for k in ("BossDefEvents", "BossMagicDefEvents") for e in stats.get(k) or []}
    edges.update(
        e[k] + 1
        for e in stats.get("BuffDebuffEvents") or []
        for k in ("StartFrame", "EndFrame")
        if k in e
    )
    hits = sorted(
        (e for e in stats.get("HitTraceEvents") or [] if e.get("Damage", 0) > 0),
        key=lambda e: -e["Damage"],
    )
    death = _first_fatal(response)
    # Prefer preceding casts at a lethal hit; revisit other parts of the battle in later rounds.
    targets = ([death["Frame"]] if death else []) + [e["Frame"] for e in hits[:4]]
    targets += sorted(edges)[:: max(1, len(edges) // 8)]
    targets += [f for lane in ready for f in lane][::3]
    targets += frames
    targets = list(dict.fromkeys(t for t in targets if 0 <= t <= end))
    if not targets:
        return []
    start = generation % len(targets)
    targets = targets[start:] + targets[:start]

    proposals, seen, windows = [], set(), set()

    def emit(kind, selected, mapped, occupied):
        if any(t < 0 or t >= horizon for t in mapped) or len(set(mapped)) != len(mapped):
            return False
        # Group members keep their fractional same-frame ordering, including exact ties.
        # Avoid newly merging with unrelated character or automatic/enemy casts.
        if any(t in occupied and t != s for s, t in zip(selected, mapped)):
            return False
        moved = sum(len(casts[s]) for s, t in zip(selected, mapped) if s != t)
        if moved < 2:
            return False
        changed = [list(lane) for lane in rows]
        for s, t in zip(selected, mapped):
            for lane, i in casts[s]:
                changed[lane][i] += t - s
        if any(row != sorted(row) for row in changed[:5]):
            return False
        key = tuple(tuple(row) for row in changed[:5])
        if key in seen:
            return False
        seen.add(key)
        q = deepcopy(request)
        _clear_controls(q)
        q["PlayerList"] = [deepcopy(units[uid]) for uid in players]
        q["UBExecTimeList"] = changed
        proposals.append((f"{kind}-{len(proposals) + 1}", q))
        return True

    forced = {int(t) for t in rows[5]}
    for anchor in targets:
        if len(proposals) >= limit:
            break
        near = min(range(len(frames)), key=lambda i: abs(frames[i] - anchor))
        width = min(2 + generation % 3, len(frames))
        first = min(max(0, near - width + 1), len(frames) - width)
        selected = frames[first : first + width]
        if (
            tuple(selected) in windows
            or forced.intersection(selected)
            or sum(len(casts[f]) for f in selected) < 2
        ):
            continue
        windows.add(tuple(selected))
        occupied = set(frames).difference(selected)
        occupied.update(forced)
        occupied.update(int(t) for lane in rows[:5] for t in lane if int(t) > end)
        # Destroy the old gates in this window, then repair each same-frame group on
        # its members' TP crossings or a nearby effect boundary, in original order.
        mapped = []
        for f in selected:
            pool = {t for lane, _ in casts[f] for t in ready[lane]}
            choices = [
                t
                for t in pool.union(edges)
                if 0 < abs(t - f) <= 120 and t not in occupied and (not mapped or t > mapped[-1])
            ]
            if not choices:
                break
            mapped.append(min(choices, key=lambda t: (t not in pool, abs(t - f), t)))
        if len(mapped) == len(selected):
            emit("repair-window", selected, mapped, occupied)
        # Align the latest group just before or after the anchor, or shift the whole block.
        offsets = [anchor - selected[-1] - 1, anchor - selected[-1] + 1, -30, 30]
        for offset in dict.fromkeys(offsets):
            if len(proposals) >= limit:
                return proposals
            if 0 < abs(offset) <= 180:
                if emit("shift-window", selected, [f + offset for f in selected], occupied):
                    break
    return proposals[:limit]
