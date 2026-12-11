"""Check observed buff receipts on opposite sides of the same boss UB.

Input is a JSON array of named arms from one experiment. "applied" rows are
[zero-based lane, zero-based UB ordinal, requested timestamp]. "physical_buffs"
rows are [application frame, target, source, positive amount, action ID].
"snapshot" rows are [boss UB frame, target, signed attack change]. "boss" lists
the observed boss UB frames. The caller selects the recipients and buff action.
The file can be a local JSON or an exact member of a ZIP. No battle is run.
"""

import argparse
from collections import Counter
import json
import math
from pathlib import Path
from zipfile import BadZipFile, ZipFile


def _int(x):
    return type(x) is int and x >= 0


def _number(x):
    return type(x) is int or (type(x) is float and math.isfinite(x))


def _rows(arm, field, checks):
    values = arm.get(field)
    if not isinstance(values, list) or any(
        not isinstance(row, list) or len(row) != len(checks)
        or any(not check(v) for check, v in zip(checks, row)) for row in values
    ):
        raise ValueError(f"{arm['name']}: invalid {field} rows")
    return values


def _view(arm):
    edits = {}
    for lane, ordinal, frame in _rows(arm, "applied", (_int, _int, _number)):
        if (lane, ordinal) in edits or frame < 0:
            raise ValueError(f"{arm['name']}: duplicate edit or negative timestamp")
        edits[lane, ordinal] = frame
    boss = arm.get("boss")
    if (not isinstance(boss, list) or not all(_int(f) for f in boss)
            or boss != sorted(set(boss))):
        raise ValueError(f"{arm['name']}: expected increasing boss UB frames")
    buffs = _rows(arm, "physical_buffs", (_int, _int, _int, _number, _int))
    snaps = _rows(arm, "snapshot", (_int, _int, _number))
    end, warnings = arm.get("end"), arm.get("warn")
    if not _int(end) or not isinstance(warnings, list) or (boss and boss[-1] > end):
        raise ValueError(f"{arm['name']}: invalid end frame or warnings")
    return edits, boss, buffs, snaps


def check_snapshot(arms, before, after, boss_ub, source, action, targets):
    """Return a conditional check of one pair, with explicit inconclusive reasons."""
    if not isinstance(arms, list) or not all(isinstance(arm, dict) for arm in arms):
        raise ValueError("expected a JSON array of named arms")
    if before == after or type(boss_ub) is not int or boss_ub < 1:
        raise ValueError("select distinct arms and a positive, one-based boss UB ordinal")
    if not (_int(source) and _int(action) and targets and all(_int(uid) for uid in targets)
            and len(set(targets)) == len(targets)):
        raise ValueError("supply one source, one action and distinct target IDs")
    selected = []
    for name in (before, after):
        matches = [arm for arm in arms if arm.get("name") == name]
        if len(matches) != 1:
            raise ValueError(f"need exactly one arm named {name!r}")
        selected.append(matches[0])
    a, b = selected
    (ea, ba, fa, sa), (eb, bb, fb, sb) = map(_view, selected)
    issues = []
    edits = [{"lane0": key[0], "ordinal0": key[1], "before": ea.get(key), "after": eb.get(key)}
             for key in sorted(ea.keys() | eb.keys()) if ea.get(key) != eb.get(key)]
    one_gate = (len(edits) == 1 and edits[0]["before"] is not None and edits[0]["after"] is not None
                and edits[0]["before"] < edits[0]["after"])
    if not one_gate:
        issues.append("edit summaries do not isolate one gate moved later")
    if ba != bb:
        issues.append("boss UB schedules differ")
    frames = [arr[boss_ub - 1] if boss_ub <= len(arr) else None for arr in (ba, bb)]
    if None in frames:
        issues.append("requested boss UB is missing")
    if a["warn"] or b["warn"] or a["end"] != b["end"]:
        issues.append("warnings or unequal end frames")
    grants = [[(frame, uid, amount) for frame, uid, src, amount, act in rows
               if src == source and act == action] for rows in (fa, fb)]
    if Counter(uid for _, uid, _ in grants[0]) != Counter(uid for _, uid, _ in grants[1]):
        issues.append("recorded buff recipients or their counts changed")
    if None not in frames:
        # Differences in a competing grant before the selected UB can change its
        # sampled attack as well. Only compare events actually present in these extracts.
        other = [Counter(tuple(row) for row in rows if row[0] <= anchor and row[1] in targets
                         and (row[2], row[4]) != (source, action))
                 for rows, anchor in zip((fa, fb), frames)]
        prior = [Counter(tuple(row) for row in rows if row[0] < anchor and row[1] in targets)
                 for rows, anchor in zip((sa, sb), frames)]
        if other[0] != other[1] or prior[0] != prior[1]:
            issues.append("other recorded grants before this UB or earlier target snapshots changed")
    outcomes = []
    for uid in targets:
        receipts = [[(f, value) for f, u, value in side if u == uid] for side in grants]
        deductions = [[v for f, u, v in rows if f == anchor and u == uid]
                      for rows, anchor in zip((sa, sb), frames)]
        row = {"unit_id": uid, "buff_receipts": receipts, "signed_snapshots": deductions,
               "after_minus_before_attack_change": None}
        if not all(len(side) == 1 for side in receipts):
            issues.append(f"{uid}: no unique matching buff on each side in the excerpt")
        else:
            (f1, amount1), (f2, amount2) = receipts[0][0], receipts[1][0]
            if one_gate and (f1 < math.floor(edits[0]["before"]) or f2 < math.floor(edits[0]["after"])):
                issues.append(f"{uid}: receipt precedes the edited request")
            if amount1 <= 0 or amount1 != amount2:
                issues.append(f"{uid}: grants differ in amount or are not positive")
            if None in frames or not (f1 < frames[0] and frames[1] < f2
                                      and f2 <= b["end"]):
                issues.append(f"{uid}: receipts do not strictly straddle the boss UB")
        if all(len(side) == 1 for side in deductions) and max(deductions[0][0], deductions[1][0]) <= 0:
            row["after_minus_before_attack_change"] = deductions[1][0] - deductions[0][0]
        else:
            issues.append(f"{uid}: expected one nonpositive snapshot per arm at the boss UB")
        outcomes.append(row)
    result = {
        "before": before, "after": after, "boss_ub_ordinal": boss_ub,
        "boss_schedules": [ba, bb], "selected_boss_frames": frames, "source": source, "action": action,
        "edits": edits, "ends": [a["end"], b["end"]], "warnings": [a["warn"], b["warn"]],
        "observed_straddle": not issues, "issues": issues, "targets": outcomes,
        "limitations": "One exported pair. The summary cannot verify complete inputs, seed identity, "
                       "lane-to-source mapping, unrecorded effects or a universal attack formula. "
                       "The full-fight score delta includes downstream effects.",
    }
    for field, label in (("score", "first_blue"), ("white", "white_damage")):
        values = [arm.get(field) for arm in selected]
        if any(v is not None and not _int(v) for v in values):
            raise ValueError(f"{field} must be a nonnegative integer when reported")
        result[label] = {"before": values[0], "after": values[1],
                         "delta": None if None in values else values[1] - values[0]}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--member", help="exact JSON member if the input is a ZIP")
    for key in ("before", "after"):
        parser.add_argument("--" + key, required=True, help="exact arm name")
    for key in ("boss-ub", "source", "action"):
        parser.add_argument("--" + key, type=int, required=True)
    parser.add_argument("--targets", type=int, required=True, nargs="+")
    args = parser.parse_args(argv)
    try:
        if args.member is None:
            data = args.input.read_text(encoding="utf-8-sig")
        else:
            with ZipFile(args.input) as z:
                if z.namelist().count(args.member) != 1:
                    raise ValueError("specify a unique JSON member")
                data = z.read(args.member).decode("utf-8-sig")
        report = check_snapshot(json.loads(data), args.before, args.after, args.boss_ub,
                                args.source, args.action, args.targets)
        print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    except (ValueError, OSError, BadZipFile) as e:
        parser.exit(1, f"snapshot_check: {e}\n")


if __name__ == "__main__":
    main()
