"""Compare independently ordered event streams by source and skill, retaining same-frame priority."""

from collections import defaultdict
from itertools import zip_longest

from .replay_diff import _context, _table, _ub_events
from .trace_intervals import buff_end_exclusive


# For each recorded skill, distinguish a timing shift from changes in recipients,
# hits, actual TP, UB priority and buff duration. Cumulative target HP belongs in
# the full diagnosis: a previous attack can change HP on every later hit.
_HIT = ("SourceUnitId", "SkillId", "ActionId", "TargetUnitId", "TargetPartsIndex",
        "DamageTypeName", "Damage", "IsCritical")
_TP = ("SourceUnitId", "SkillId", "ActionId", "TargetUnitId", "SetEnergyTypeName",
       "EnergyBefore", "EnergyAfter", "EnergyCap", "AppliedDelta", "OverflowDelta", "CrossedReady")
_BUFF = ("SourceUnitId", "SkillId", "ActionId", "TargetUnitId", "BuffParamKindName",
         "IsBuff", "Value", "EndFrame", "IsActiveAtBattleEnd")


def _observations(response):
    stats = response.get("Stats")
    if not isinstance(stats, dict):
        stats = {}
    buffs = _table(stats, "BuffDebuffEvents", _BUFF, "StartFrame")
    for row in buffs or ():
        end = buff_end_exclusive(row, response["BattleFrames"])
        if end is not None:
            row["ObservedDurationFrames"] = end - row["Frame"]
            del row["EndFrame"]
    return {
        "ub": _ub_events(stats, response["PlayerList"]),
        "skill": _table(stats, "SkillExecEvents", ("UnitId", "SkillId", "ActionId", "EndFrame"), "StartFrame"),
        "hit": _table(stats, "HitTraceEvents", _HIT),
        "tp": _table(stats, "TpChangeEvents", _TP),
        "buff": buffs,
    }


def _group(row):
    if "UnitIds" in row:
        # Several units with precisely the same native stamp have unknown internal order.
        return tuple(row["UnitIds"]), None
    return (row.get("SourceUnitId", row.get("UnitId")),), row["SkillId"]


def _label(key):
    units, skill = key
    if skill is None:
        return {"units": list(units)}
    return {"unit": units[0], "skill": skill}


def _payload(row):
    data = {k: v for k, v in row.items() if k not in ("Frame", "UnitIds", "UnitId", "SourceUnitId", "SkillId")}
    if "EndFrame" in data:
        end = data.pop("EndFrame")
        # Keep an unknown native endpoint distinct from a measured duration.
        if end < 0:
            data["EndFrame"] = end
        else:
            data["DurationFrames"] = end - row["Frame"]
    return data


def _first_change(left, right):
    timing = effect = None
    for n, (a, b) in enumerate(zip_longest(left, right), 1):
        if a is None or b is None:
            if effect is None:
                effect = {"ordinal": n, "frames": [a and a["Frame"], b and b["Frame"]], "fields": ["presence"]}
            break
        if timing is None and a["Frame"] != b["Frame"]:
            timing = {"ordinal": n, "frames": [a["Frame"], b["Frame"]]}
        if effect is None:
            av, bv = _payload(a), _payload(b)
            if av != bv:
                fields = {k: [av.get(k), bv.get(k)] for k in sorted(av.keys() | bv.keys()) if av.get(k) != bv.get(k)}
                effect = {"ordinal": n, "frames": [a["Frame"], b["Frame"]], "fields": fields}
        if timing and effect:
            break
    return timing, effect


def _compact_stream(left, right, limit):
    if left is None or right is None:
        return {"unavailable": [name for name, rows in (("baseline", left), ("candidate", right)) if rows is None]}
    by_left, by_right = defaultdict(list), defaultdict(list)
    for table, grouped in ((left, by_left), (right, by_right)):
        for row in table:
            if "UnitIds" in row:
                # Keep the unresolved tie in the global order, but give each
                # participant its own cast ordinal in the local comparison.
                for unit in row["UnitIds"]:
                    grouped[((unit,), None)].append(row)
            else:
                grouped[_group(row)].append(row)
    result = {"counts": [len(left), len(right)]}
    # Per-skill grouping alone would miss two actors swapping order at an identical frame.
    for n, (a, b) in enumerate(zip_longest(left, right), 1):
        if a is None or b is None or _group(a) != _group(b):
            result["first_group_order_change"] = {
                "ordinal": n, "sides": [None if row is None else {"frame": row["Frame"], **_label(_group(row))}
                                         for row in (a, b)]}
            break
    changes = []
    for key in by_left.keys() | by_right.keys():
        a, b = by_left[key], by_right[key]
        timing, effect = _first_change(a, b)
        if timing is None and effect is None:
            continue
        entry = {**_label(key), "counts": [len(a), len(b)]}
        if timing:
            entry["first_timing"] = timing
        if effect:
            entry["first_effect"] = effect
        if "Damage" in (a or b)[0]:
            entry["damage_delta"] = sum(row["Damage"] for row in b) - sum(row["Damage"] for row in a)
        first = effect or timing
        frame = min(f for f in first["frames"] if f is not None)
        changes.append(((effect is None, frame, key), entry))
    result["changed_groups"] = len(changes)
    result["examples"] = [entry for _, entry in sorted(changes)[:limit]]
    return result


def compact_compare(baseline, candidate, limit=3):
    """Compare reported fields, aligned within each source/skill by ordinal. No simulation or pruning."""
    if type(limit) is not int or limit < 0:
        raise ValueError("limit must be a nonnegative integer")
    reasons = _context(baseline, candidate)
    context = {"status": "blocked" if reasons else "matched_response_fields", "reasons": reasons,
               "unverified": "Check original requests, engine/database versions and unreported settings independently."}
    result = {"comparability": context}
    if reasons:
        return result
    left, right = _observations(baseline), _observations(candidate)
    result.update(seed=baseline["CurrentSeed"], battle_end=[[r["BattleFrames"], r["Result"]] for r in (baseline, candidate)],
                  example_limit_per_stream=limit,
                  streams={name: _compact_stream(rows, right[name], limit) for name, rows in left.items()})
    return result
