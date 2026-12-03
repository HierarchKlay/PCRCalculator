"""Transfer coordinated groups of actual UB timings from a private demonstration."""

from copy import deepcopy
from statistics import median

from .expert_starts import _nearest
from .refinement import freeze_observed


def _slice(rows, left, right):
    return {uid: [f for f in frames if left <= int(f) <= right] for uid, frames in rows.items()}


def _group(rows):
    return tuple((uid, tuple(frames)) for uid, frames in rows.items() if frames)


def demonstration_blocks(model, roster, horizon):
    """Index whole-track coalitions and dense, non-overlapping donor windows by unit ID."""
    blocks = {}
    for record in _nearest(model, roster):
        rows = {uid: record["rows"][str(uid)] for uid in roster if str(uid) in record["rows"]}
        rows = _slice(rows, 0, horizon)
        active = [uid for uid, frames in rows.items() if frames]
        if len(active) < 2:
            continue
        # Four cooperating actors can matter even when all five have a demonstration.
        coalitions = [active] + ([active[:i] + active[i + 1:] for i in range(5)] if len(active) == 5 else [])
        for coalition in coalitions:
            group = _group({uid: rows[uid] for uid in coalition})
            blocks.setdefault(("team", 0, horizon, group), record["source"])
        frames = sorted({int(f) for row in rows.values() for f in row})
        windows = []
        for start in frames:
            close = _group(_slice(rows, start, start + 90))
            if len(close) < 2:
                continue
            left, right = max(0, start - 180), min(horizon, start + 300)
            group = _group(_slice(rows, left, right))
            windows.append((-len(close), -len(group), start, left, right, group))
        centers = []
        for _, _, center, left, right, group in sorted(windows):
            if all(abs(center - prev) > 300 for prev in centers):
                blocks.setdefault(("window", left, right, group), record["source"])
                centers.append(center)
    return [(kind, l, r, group, source) for (kind, l, r, group), source in blocks.items()]


def joint_demo_moves(request, response, blocks, *, generation, limit):
    """Keep the recipient prefix/suffix and transplant the group's relative timing and priority."""
    if limit < 1 or not blocks:
        return []
    frozen = freeze_observed(request, response)
    if frozen is None:
        return []
    rows = frozen["UBExecTimeList"]
    lanes = {p["unitId"]: i for i, p in enumerate(frozen["PlayerList"])}
    horizon = int(request.get("BattleTime") or 90) * 60 - 1
    found = {}
    # Alternate short window and entire coalition. Rotate through demonstrators over generations.
    streams = [[b for b in blocks if b[0] == kind] for kind in ("window", "team")]
    for stream in streams:
        if stream:
            start = (generation * max(1, limit // 2)) % len(stream)
            stream[:] = stream[start:] + stream[:start]
    for i in range(max(map(len, streams))):
        for stream in streams:
            if i >= len(stream):
                continue
            kind, left, right, group, source = stream[i]
            shift = 0
            if kind == "window":
                # A shared integer shift respects donor inter-actor gaps and same-frame order.
                offsets = []
                for uid, frames in group:
                    recipient = rows[lanes[uid]]
                    if recipient:
                        first = int(frames[0])
                        nearest = min(recipient, key=lambda f: abs(int(f) - first))
                        offsets.append(int(nearest) - first)
                if offsets:
                    shift = max(-left, min(horizon - right, round(median(offsets))))
            lo, hi = left + shift, right + shift
            changed = deepcopy(rows)
            changed_roles = 0
            for uid, frames in group:
                lane = lanes[uid]
                incoming = [round(f + shift, 6) for f in frames]
                before = [f for f in rows[lane] if int(f) < lo]
                after = [f for f in rows[lane] if int(f) > hi]
                changed[lane] = before + incoming + after
                changed_roles += changed[lane] != rows[lane]
            if changed_roles < 2:
                continue
            key = tuple(tuple(row) for row in changed)
            if key not in found:
                q = deepcopy(frozen)
                q["UBExecTimeList"] = changed
                found[key] = (f"demo-{kind}-{source[:12]}-{left}-{shift:+d}-{len(group)}", q)
                if len(found) >= limit:
                    return list(found.values())
    return list(found.values())
