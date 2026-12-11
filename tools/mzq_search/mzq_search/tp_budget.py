"""Compare one player's observed TP income, readiness and UB casts across two axes."""
import argparse
from itertools import zip_longest
import json
from math import fsum, isclose, isfinite
from pathlib import Path

from .replay_diff import _context, _ub_events


def _number(value):
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("expected a finite number")
    return value


def _amount(value):
    if _number(value) < 0:
        raise ValueError("expected a nonnegative amount")
    return value


def _frames(value, *, integer=False):
    if not isinstance(value, list):
        raise ValueError("expected an array of ordered event frames")
    for frame in value:
        if _number(frame) < 0 or (integer and type(frame) is not int):
            raise ValueError("invalid event frame")
    if value != sorted(value):
        raise ValueError("events out of frame order")
    return value


def _native(response, unit, stop):
    party = response["PlayerList"]
    if unit not in [p["unitId"] for p in party]:
        raise ValueError("target is outside the ordinary player roster")
    stats = response.get("Stats") or {}
    if not isinstance(stats, dict):
        raise ValueError("invalid Stats")
    ub = _ub_events(stats, party)
    # Use the original array to preserve the ordinal encoded in fractional stamps.
    casts = None if ub is None else [
        f for f in _frames(stats["UBTime"][[p["unitId"] for p in party].index(unit)]) if int(f) <= stop
    ]
    entries = stats.get("TpChangeEvents")
    rows = []
    if entries is not None and not isinstance(entries, list):
        raise ValueError("invalid TpChangeEvents")
    for row in entries or []:
        if not isinstance(row, dict) or type(row.get("TargetUnitId")) is not int:
            raise ValueError("unidentified TP event recipient")
        if row["TargetUnitId"] != unit:
            continue
        frame = row.get("Frame")
        if type(frame) is not int or not 0 <= frame <= response["BattleFrames"]:
            raise ValueError("invalid TP event frame")
        if frame <= stop:
            rows.append(row)
    # Native append order breaks ties within this table.
    frames = _frames([r["Frame"] for r in rows], integer=True)
    if not rows:
        return {"tp_status": "no_recipient_rows", "casts": casts}
    raw, overflow, accepted, spends, crossings, gaps = [], [], [], [], [], []
    previous = None
    for f, row in zip(frames, rows):
        before, after, cap = (_amount(row.get(k)) for k in ("EnergyBefore", "EnergyAfter", "EnergyCap"))
        grant, waste, delta = (_number(row.get(k)) for k in ("DeltaBeforeCap", "OverflowDelta", "AppliedDelta"))
        if cap <= 0 or not isinstance(row.get("SetEnergyTypeName"), str) or type(row.get("CrossedReady")) is not bool:
            raise ValueError("missing TP channel data")
        if not (isclose(grant - delta, waste, abs_tol=1e-6)
                and isclose(after - before, delta, abs_tol=1e-6)):
            raise ValueError("inconsistent TP deltas")
        if previous is not None and not isclose(before, previous, abs_tol=1e-6):
            gaps.append(f)
        previous = after
        if grant > 0:
            raw.append(grant)
            overflow.append(waste)
            accepted.append(delta)
        if row["SetEnergyTypeName"] == "BY_USE_SKILL" and delta < 0:
            spends.append(-delta)
        if row["CrossedReady"]:
            crossings.append(f)
    return {"tp_status": "observed_rows_only", "rows": len(rows),
            "raw_positive": fsum(raw), "positive_overflow": fsum(overflow),
            "applied_positive": fsum(accepted), "observed_ub_spend": fsum(spends),
            "first_observed_tp_before": rows[0]["EnergyBefore"], "last_event_frame": frames[-1],
            "last_observed_tp_after": previous, "tp_discontinuity_frames": gaps,
            "crossings": crossings, "casts": casts}


def _first(a, b):
    if a is None or b is None:
        return None
    for ordinal, (x, y) in enumerate(zip_longest(a, b), 1):
        if x != y:
            direction = ("candidate_only" if x is None else "baseline_only" if y is None
                         else "earlier" if y < x else "later")
            # Fractions in cast stamps are same-frame order codes, not elapsed time.
            if x is not None and y is not None and int(x) == int(y):
                direction = "same_frame_order"
            return {"ordinal": ordinal, "baseline": x, "candidate": y, "change": direction}
    return {"change": "unchanged"}


def _comparison(a, b):
    delta = {k: b[k] - a[k] for k in
             ("raw_positive", "positive_overflow", "applied_positive", "observed_ub_spend",
              "reported_terminal_tp")
             if k in a and k in b}
    for key in ("crossings", "casts"):
        if a.get(key) is not None and b.get(key) is not None:
            delta[key + "_count"] = len(b[key]) - len(a[key])
    return {"baseline": a, "candidate": b, "candidate_minus_baseline": delta,
            "first_ordinal_crossing_change": _first(a.get("crossings"), b.get("crossings")),
            "first_ordinal_cast_change": _first(a.get("casts"), b.get("casts"))}


def compare_replay_budgets(baseline, candidate, unit, through_frame=None):
    """Read the stock /simulate result; compare only the common inclusive time horizon."""
    problems = _context(baseline, candidate)
    if problems:
        raise ValueError(", ".join(problems))
    if type(unit) is not int or unit <= 0:
        raise ValueError("expected a positive unit ID")
    ends = [v["BattleFrames"] for v in (baseline, candidate)]
    common = min(ends)
    stop = common if through_frame is None else through_frame
    if type(stop) is not int or not 0 <= stop <= common:
        raise ValueError("through_frame must lie inside both replays")
    return dict(_comparison(*(_native(v, unit, stop) for v in (baseline, candidate))),
                unit=unit, seed=baseline["CurrentSeed"], battle_end_frames=ends, through_frame=stop,
                scope=("Native recorded player TP changes at or before the common cutoff. Stock traces omit "
                       "fully capped grants, ordinary drains and certain resets. Last observed TP may differ "
                       "from terminal TP. An observed crossing is not evidence of another cast. "
                       "Confirm engine build and non-axis request settings separately."))


def compare_export_budgets(document, baseline, candidate, unit, *, root=None, totals=None):
    """Read a named trial map containing tp[] role rows, or explicitly mapped per-role totals."""
    if type(unit) is not int or unit <= 0:
        raise ValueError("expected a positive unit ID")
    if root is not None:
        document = document[root]

    def read(name):
        trial = document[name]
        if totals is not None:
            if len(totals) != 3 or len(set(totals)) != 3:
                raise ValueError("map three distinct role-specific fields for raw, overflow and terminal TP")
            raw, waste, terminal = (_amount(trial[key]) for key in totals)
            if waste > raw:
                raise ValueError("overflow exceeds recorded positive income")
            return {"tp_status": "reported_totals", "raw_positive": raw, "positive_overflow": waste,
                    "applied_positive": raw - waste, "reported_terminal_tp": terminal}
        rows = [r for r in trial["tp"] if r["id"] == unit]
        if len(rows) != 1:
            raise ValueError("expected one TP export row for the selected unit in each trial")
        row = rows[0]
        # grants[] in this export covers selected sources; it cannot recover all income.
        return {"tp_status": "reported_role_row", "reported_terminal_tp": _amount(row["end"]),
                "positive_overflow": _amount(row["waste"]), "crossings": _frames(row["ready"], integer=True),
                "casts": _frames(row["casts"])}

    return dict(_comparison(read(baseline), read(candidate)), unit=unit, names=[baseline, candidate],
                totals_fields=totals, scope=("Reported trial summaries. Check seed, horizon, engine, recipient "
                "and configuration against the source. In totals mode unit attribution comes from the "
                "supplied column names. A lower overflow alone cannot prove another UB is possible."))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    replay = sub.add_parser("replay", help="read two native, single-battle responses")
    replay.add_argument("baseline", type=Path)
    replay.add_argument("candidate", type=Path)
    replay.add_argument("--through-frame", type=int)
    export = sub.add_parser("export", help="read two named trials from one JSON export")
    export.add_argument("document", type=Path)
    export.add_argument("--baseline", required=True)
    export.add_argument("--candidate", required=True)
    export.add_argument("--root", help="top-level field containing the named trials")
    export.add_argument("--totals", nargs=3, metavar=("RAW", "OVERFLOW", "TERMINAL"),
                        help="three scalar fields specific to the selected unit (alternative to tp[] rows)")
    for cmd in (replay, export):
        cmd.add_argument("--unit", required=True, type=int)
    args = parser.parse_args(argv)

    def load(path):
        return json.loads(path.read_text(encoding="utf-8-sig"))

    try:
        if args.command == "replay":
            report = compare_replay_budgets(load(args.baseline), load(args.candidate), args.unit, args.through_frame)
        else:
            report = compare_export_budgets(load(args.document), args.baseline, args.candidate, args.unit,
                                            root=args.root, totals=args.totals)
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    except (KeyError, TypeError, ValueError, OSError) as exc:
        parser.exit(2, f"invalid TP comparison: {exc}\n")


if __name__ == "__main__":
    main()
