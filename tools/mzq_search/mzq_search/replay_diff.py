"""Locate observed differences between two single-battle /simulate responses."""

import math
from collections import defaultdict
from itertools import zip_longest


# Stable sorting below preserves each native table's own order on a tied frame.
# Only UBTime explicitly encodes a same-frame ordinal. No inter-table order exists.
_ACTOR = ("SourceUnitId", "SkillId", "ActionId")
_TP = _ACTOR + ("SetEnergyTypeName", "TargetUnitId")
_HIT = _ACTOR + ("DamageTypeName", "TargetUnitId", "TargetPartsIndex")
_TP_VALUES = ("EnergyBefore", "EnergyAfter", "EnergyCap", "AppliedDelta", "OverflowDelta")
_HIT_VALUES = ("Damage", "IsCritical", "RemainingHp")
_STREAM_VALUES = {
    "actual_ub": (), "tp_flow": _TP_VALUES, "tp_ready": (), "skill_start": (),
    "hit": _HIT_VALUES, "first_observed_ko": (), "battle_end": (),
}


def _context(a, b):
    problems = []
    for side, result in (("baseline", a), ("candidate", b)):
        if not isinstance(result, dict):
            problems.append(f"{side}: expected a single /simulate response object")
            continue
        outcome = result.get("Result")
        if result.get("Success") is not True or type(outcome) is not int or outcome not in (0, 1, 2):
            problems.append(f"{side}: unsuccessful or invalid battle result")
        seed = result.get("CurrentSeed")
        once = result.get("OnceResult") or {}
        if type(seed) is not int or not isinstance(once, dict) or once.get("randomSeed", seed) != seed:
            problems.append(f"{side}: missing or inconsistent seed")
        if type(result.get("BattleFrames")) is not int or result["BattleFrames"] < 0:
            problems.append(f"{side}: missing or invalid BattleFrames")
        for key in ("PlayerList", "EnemyList"):
            rows = result.get(key)
            if not rows or not isinstance(rows, list) or not all(
                isinstance(r, dict) and type(r.get("unitId")) is int for r in rows
            ):
                problems.append(f"{side}: invalid {key}")
            elif key == "PlayerList" and len({r["unitId"] for r in rows}) != len(rows):
                problems.append(f"{side}: duplicate player IDs")
        if any(result.get(k) for k in ("ResultList", "CurrentSeedList", "BattleFramesList")):
            problems.append(f"{side}: expected a single battle, received a batch result")
        check = result.get("Validation")
        if isinstance(check, dict) and check.get("Checked") is True and check.get("Ok") is not True:
            problems.append(f"{side}: failed engine validation")
    if not problems:
        if a["CurrentSeed"] != b["CurrentSeed"]:
            problems.append("different CurrentSeed")
        for key in ("PlayerList", "EnemyList"):
            # Resolved units include gear, progression, enemy record IDs and lane order.
            if _unit_settings(a[key]) != _unit_settings(b[key]):
                problems.append(f"different {key} order, units or attributes")
        for key in ("TalentLevel", "TalentSkill", "TeamSkill"):
            if a.get(key) != b.get(key):
                problems.append(f"different or missing {key}")
        va, vb = a.get("Validation"), b.get("Validation")
        if all(isinstance(v, dict) and v.get("Checked") is True for v in (va, vb)):
            for key in ("LimitFrames", "MainEnemyId", "MainInitialCurrentHp", "MainInitialMaxHp"):
                if va.get(key) != vb.get(key):
                    problems.append(f"different or missing Validation.{key}")
    return problems


def _unit_settings(rows):
    return [{k: v for k, v in row.items() if k != "name"} for row in rows]


def _ub_events(stats, players):
    rows = stats.get("UBTime")
    if not isinstance(rows, list) or len(rows) != len(players):
        return None
    tied = defaultdict(list)
    for player, entries in zip(players, rows):
        if not isinstance(entries, list):
            return None
        for stamp in entries:
            if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0:
                return None
            frame = int(stamp)
            order = round((stamp - frame) * 1000)
            tied[frame, order].append(player["unitId"])
    if not tied:  # The response alone cannot distinguish disabled logging from no casts.
        return None
    return [
        {"Frame": frame, "Order": order, "UnitIds": sorted(tied[frame, order])}
        for frame, order in sorted(tied)
    ]


def _table(stats, name, fields, frame_key="Frame"):
    rows = stats.get(name)
    # With lightweight CalcStats, MZQ can serialize an uncollected channel as [].
    if not isinstance(rows, list) or not rows:
        return None
    events = []
    for row in rows:
        if not isinstance(row, dict) or type(row.get(frame_key)) is not int or row[frame_key] < 0:
            return None
        if not all(_valid_field(key, row.get(key)) for key in fields):
            return None
        events.append({"Frame": row[frame_key], **{key: row[key] for key in fields}})
    return sorted(events, key=lambda e: e["Frame"])


def _valid_field(key, value):
    if key in ("CrossedReady", "IsCritical", "IsBuff", "IsActiveAtBattleEnd"):
        return type(value) is bool
    if key.endswith("Name"):
        return isinstance(value, str) and bool(value)
    if key in _TP_VALUES or key in ("RemainingHp", "Damage", "Value"):
        return type(value) is int or (type(value) is float and math.isfinite(value))
    return type(value) is int


def _streams(response):
    stats = response.get("Stats") or {}
    if not isinstance(stats, dict):
        stats = {}
    players = response["PlayerList"]
    party = {r["unitId"] for r in players}
    tp = _table(stats, "TpChangeEvents", _TP + _TP_VALUES)
    crossings = _table(stats, "TpChangeEvents", _TP + ("CrossedReady",))
    ready = None
    if crossings is not None:
        ready = [e for e in crossings if e["CrossedReady"]]
    health = _table(stats, "HitTraceEvents", ("TargetUnitId", "RemainingHp"))
    first_ko = None
    if health is not None:
        first_ko, seen = [], set()
        for event in health:
            unit = event["TargetUnitId"]
            if unit in party and event["RemainingHp"] <= 0 and unit not in seen:
                first_ko.append({"Frame": event["Frame"], "TargetUnitId": unit})
                seen.add(unit)
    return {
        "actual_ub": _ub_events(stats, players),
        "tp_flow": tp,
        "tp_ready": ready,
        "skill_start": _table(stats, "SkillExecEvents", ("UnitId", "SkillId", "ActionId"), "StartFrame"),
        "hit": _table(stats, "HitTraceEvents", _HIT + _HIT_VALUES),
        "first_observed_ko": first_ko,
        "battle_end": [{"Frame": response["BattleFrames"], "Result": response["Result"]}],
    }


def _prefix(a, b, ignored, shared_end):
    """Compare ordered observations until the first mismatch, without matching a later row by guess."""
    for index, (left, right) in enumerate(zip_longest(a, b)):
        if left is None or right is None:
            fields = ["presence"]
        else:
            fields = [k for k in left if k not in ignored and left[k] != right[k]]
        if fields:
            frame = min(e["Frame"] for e in (left, right) if e is not None)
            return {
                "common_prefix_events": index,
                "first_difference": {
                    "frame": frame, "fields": fields, "baseline": left, "candidate": right,
                    "after_shorter_battle": frame > shared_end,
                },
            }
    return {"common_prefix_events": len(a), "first_difference": None}


def _earliest(streams, layer):
    differences = {
        name: data[layer]["first_difference"]["frame"] for name, data in streams.items()
        if data.get(layer) and data[layer]["first_difference"]
    }
    if not differences:
        return None
    frame = min(differences.values())
    return {"frame": frame, "streams": [name for name, time in differences.items() if time == frame]}


def compare_replays(baseline: dict, candidate: dict) -> dict:
    """Find the first differences in reported event fields for a same-condition axis comparison.

    'structure' ignores numeric damage/TP payloads; 'full' also checks their values.
    Exact same UB stamps are an unordered group. Common-prefix counts for UB refer
    to those groups. 'first_observed_ko' records only the first nonpositive HP hit
    per player, and supplies no authoritative death, revival or final HP state.
    """
    problems = _context(baseline, candidate)
    report = {
        "comparability": {
            "status": "blocked" if problems else "matched_response_fields",
            "reasons": problems,
            "unverified": "Confirm identical server/database build and non-axis settings from the requests.",
        },
        "streams": {},
    }
    if problems:
        return report
    report["seed"] = baseline["CurrentSeed"]
    report["interpretation"] = (
        "First differing recorded rows, not causal attribution. Ties between tables have no "
        "reported order. UB units sharing an exact stamp have no reported internal order. "
        "KO evidence is the first hit showing nonpositive HP per ally; final survival is unknown."
    )
    left, right = _streams(baseline), _streams(candidate)
    end = min(baseline["BattleFrames"], candidate["BattleFrames"])
    for name, values in _STREAM_VALUES.items():
        a, b = left[name], right[name]
        if a is None or b is None:
            report["streams"][name] = {
                "status": "unavailable",
                "unavailable_sides": [k for k, v in (("baseline", a), ("candidate", b)) if v is None],
            }
            continue
        report["streams"][name] = {
            "status": "compared", "baseline_count": len(a), "candidate_count": len(b),
            "full": _prefix(a, b, (), end), "structure": _prefix(a, b, values, end),
        }
    report["first_observed"] = {k: _earliest(report["streams"], k) for k in ("full", "structure")}
    return report
