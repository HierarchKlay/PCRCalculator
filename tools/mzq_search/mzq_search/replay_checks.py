"""Check observable claims against one MZQ battle response.

Each check has name, event, and optional min_count (default 1), from_frame,
by_frame (both inclusive), and before_event. The latter requires an anchor
event in the same window and counts rows strictly before its first occurrence.
Hit rows are positive recorded damage instances, including multi-hit rows.
TP rows cover ordinary player recipients only. Fully capped gains and ordinary
drains aren't emitted. AppliedDelta is post-cap and BY_USE_SKILL records UB
energy consumption. If a window outlives the battle, only events that actually
happened in the fight count. An early wipe can therefore fail a count check.
These observations do not establish why a replay produced its damage.
"""

from dataclasses import dataclass
from math import isfinite


_TABLE = {"hit": "HitTraceEvents", "tp": "TpChangeEvents"}
_FIELDS = {
    "source_unit_id": "SourceUnitId",
    "target_unit_id": "TargetUnitId",
    "skill_id": "SkillId",
    "skill_ids": "SkillId",
    "action_id": "ActionId",
    "action_ids": "ActionId",
    "part": "TargetPartsIndex",
    "crossed_ready": "CrossedReady",
    "min_applied": "AppliedDelta",
    "min_remaining_hp": "RemainingHp",
    "tp_type": "SetEnergyTypeName",
}
_COMMON = {"kind", "source_unit_id", "target_unit_id", "skill_id", "skill_ids"}
_ALLOWED = {
    "hit": _COMMON | {"action_id", "action_ids", "part", "min_remaining_hp"},
    "tp": _COMMON | {"crossed_ready", "min_applied", "tp_type"},
}


def _object(value, keys, path):
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be an object")
    extra = set(value) - keys
    if extra:
        raise ValueError(f"{path} has unknown field(s): {', '.join(map(str, extra))}")


def _integer(value, minimum):
    return type(value) is int and value >= minimum


def _number(value):
    return type(value) is int or (type(value) is float and isfinite(value))


def _valid_field(name, value):
    if name == "crossed_ready":
        return type(value) is bool
    if name in ("min_applied", "min_remaining_hp"):
        return _number(value)
    if name == "tp_type":
        return isinstance(value, str) and bool(value.strip())
    return _integer(value, -1 if name == "part" else 0)


def _validate_event(event, path):
    if not isinstance(event, dict) or event.get("kind") not in ("hit", "tp"):
        raise ValueError(f"{path}.kind must be hit or tp")
    _object(event, _ALLOWED[event["kind"]], path)
    for field in ("skill", "action"):
        plural = field + "_ids"
        if plural in event:
            values = event[plural]
            if (field + "_id" in event or not isinstance(values, list) or not values
                    or any(not _integer(i, 0) for i in values) or len(set(values)) != len(values)):
                raise ValueError(f"{path}.{plural} requires distinct IDs and excludes the singular selector")
    for key, value in event.items():
        if key not in ("kind", "skill_ids", "action_ids") and not _valid_field(key, value):
            raise ValueError(f"invalid {path}.{key}: {value!r}")


def validate_replay_checks(spec: dict) -> None:
    """Reject typos, duplicate names, invalid frame windows and unsupported fields."""
    _object(spec, {"checks"}, "spec")
    if not isinstance(spec.get("checks"), list) or not spec["checks"]:
        raise ValueError("spec.checks must be a nonempty list")
    names = set()
    for i, check in enumerate(spec["checks"]):
        path = f"checks[{i}]"
        _object(check, {"name", "event", "from_frame", "by_frame", "before_event", "min_count"}, path)
        name = check.get("name")
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError(f"{path}.name must be a nonempty unique string")
        names.add(name)
        _validate_event(check.get("event"), f"{path}.event")
        if "before_event" in check:
            _validate_event(check["before_event"], f"{path}.before_event")
        for key, minimum in (("min_count", 1), ("from_frame", 0), ("by_frame", 0)):
            if key in check and not _integer(check[key], minimum):
                raise ValueError(f"{path}.{key} must be an integer >= {minimum}")
        if "by_frame" in check and check["by_frame"] < check.get("from_frame", 0):
            raise ValueError(f"{path}.by_frame precedes from_frame")


@dataclass
class _Evidence:
    # Position within a single append-only table breaks ties for that table only.
    rows: list
    possible_extra: int | None = 0
    reason: str | None = None


def _trace_problem(trace):
    if trace.get("Success") is False:
        return "unsuccessful_replay"
    if any(trace.get(key) for key in ("ResultList", "CurrentSeedList", "BattleFramesList")):
        return "aggregate_replay"
    validation = trace.get("Validation")
    if isinstance(validation, dict) and validation.get("Checked") is True and validation.get("Ok") is not True:
        return "failed_replay_validation"
    return None


def _observe(trace, event, start, end):
    stats = trace.get("Stats")
    table = _TABLE[event["kind"]]
    entries = stats.get(table) if isinstance(stats, dict) else None
    if not isinstance(entries, list) or not entries:
        # BattleStatistics returns [] even when the corresponding trace flag is off.
        return _Evidence([], None, f"unobserved_{table}")

    if event["kind"] == "tp" and "target_unit_id" in event:
        players = trace.get("PlayerList")
        if isinstance(players, list) and players and all(
            isinstance(p, dict) and _integer(p.get("unitId"), 0) for p in players
        ):
            if event["target_unit_id"] not in {p["unitId"] for p in players}:
                return _Evidence([], None, "tp_recipient_outside_player_trace")

    rows = []
    incomplete = 0
    for index, row in enumerate(entries):
        if not isinstance(row, dict):
            incomplete += 1
            continue
        frame = row.get("Frame")
        timed = _integer(frame, 0)
        if timed and (frame < start or (end is not None and frame > end)):
            continue
        uncertain = not timed
        for key, expected in event.items():
            if key == "kind":
                continue
            actual = row.get(_FIELDS[key])
            if not _valid_field(key, actual):
                uncertain = True
            else:
                if key in ("skill_ids", "action_ids"):
                    matches = actual in expected
                elif key in ("min_applied", "min_remaining_hp"):
                    matches = actual >= expected
                else:
                    matches = actual == expected
                if not matches:
                    break
        else:
            if uncertain:
                incomplete += 1
            else:
                rows.append((frame, index))
    return _Evidence(sorted(rows), incomplete, "incomplete_event_rows" if incomplete else None)


def _evaluate(trace, check, trace_problem):
    start, end = check.get("from_frame", 0), check.get("by_frame")
    minimum = check.get("min_count", 1)
    event = check["event"]
    anchor_frame = None

    def result(status, frames, exact, why=None):
        return {
            "name": check["name"],
            "status": status,
            "min_count": minimum,
            "count": len(frames) if frames is not None else None,
            "count_exact": exact,
            "frames": frames,
            "from_frame": start,
            "by_frame": end,
            "anchor_frame": anchor_frame,
            "reason": why,
        }

    if trace_problem:
        return result("unknown", None, False, trace_problem)
    evidence = _observe(trace, event, start, end)
    rows, extra, reason = evidence.rows, evidence.possible_extra, evidence.reason

    if "before_event" in check:
        anchor = check["before_event"]
        anchor_evidence = _observe(trace, anchor, start, end)
        if anchor_evidence.possible_extra != 0:
            # The first reliable anchor could move earlier if a row is missing.
            return result("unknown", None, False, anchor_evidence.reason)
        if not anchor_evidence.rows:
            return result("fail", [], True, "anchor_absent")
        first_anchor = anchor_evidence.rows[0]
        anchor_frame = first_anchor[0]
        if event["kind"] == anchor["kind"]:
            rows = [row for row in rows if row < first_anchor]
        else:
            ties = sum(frame == anchor_frame for frame, _ in rows)
            rows = [row for row in rows if row[0] < anchor_frame]
            if ties and extra is not None:
                extra += ties
                reason = "same_frame_cross_table_order"

    frames = [frame for frame, _ in rows]
    if len(frames) >= minimum:
        return result("pass", frames, extra == 0, reason)
    if extra is None:
        return result("unknown", None, False, reason)
    if len(frames) + extra >= minimum:
        return result("unknown", frames, False, reason)
    return result("fail", frames, extra == 0, reason or "count_below_minimum")


def evaluate_replay_checks(trace: dict, spec: dict) -> list[dict]:
    """Evaluate each check independently in spec order. Inexact counts are lower bounds."""
    validate_replay_checks(spec)
    if not isinstance(trace, dict):
        raise ValueError("trace must be one MZQ battle response object")
    trace_problem = _trace_problem(trace)
    return [_evaluate(trace, check, trace_problem) for check in spec["checks"]]
