"""Audit paired first-blue scores, representative cycles, and build/timing experiments offline.

Read UTF-8(-BOM) CSV/JSON files, or 'archive.zip!member' without extracting.
CSV comparisons assume the caller has checked versions, draw counts and the
meaning of the chosen columns. Representative white damage is a separate metric.
"""

import argparse
import csv
import io
import json
import math
from pathlib import Path
import re
from statistics import mean
from zipfile import BadZipFile, ZipFile


def _integer(value, name):
    if type(value) is int or isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+", value):
        return int(value)
    raise ValueError(f"invalid integer for {name}: {value!r}")


def _damage(value):
    value = _integer(value, "damage")
    if value < 0:
        raise ValueError("negative damage")
    return value


def _stats(values):
    return {"mean": mean(values), "min": min(values), "max": max(values)}


def _effects(values):
    return {**_stats(values), "wins": sum(x > 0 for x in values),
            "ties": values.count(0), "losses": sum(x < 0 for x in values)}


def _number(value):
    if isinstance(value, bool):
        raise ValueError("invalid TP or frame")
    value = float(value)
    if not math.isfinite(value) or value < 0:
        raise ValueError("expected non-negative finite TP or frame")
    return value


def _series(raw):
    values = json.loads(raw)
    if not isinstance(values, list):
        raise ValueError("frame series must be a JSON array")
    values = [_number(v) for v in values]
    if any(b < a for a, b in zip(values, values[1:])):
        raise ValueError("frame series out of order")
    return values


def _representative_tp(rows, arms):
    roles = [{} for _ in arms]
    for row in rows:
        if row["方案"] not in arms:
            continue
        by_role = roles[arms.index(row["方案"])]
        role = row["角色"]
        if not role or role in by_role:
            raise ValueError(f"missing or duplicate actor: {role}")
        by_role[role] = {"casts": _series(row["实放帧"]), "ready": _series(row["跨满帧"]),
                         "end_tp": _number(row["终盘TP"]), "overflow": _number(row["全刀溢出"])}
    if not all(roles):
        raise ValueError("representative TP rows missing for a selected arm")
    actors = {}
    for role in sorted(roles[0].keys() | roles[1].keys()):
        a, b = (arm.get(role) for arm in roles)
        delta = None if a is None or b is None else len(b["casts"]) - len(a["casts"])
        actors[role] = {"baseline": a, "candidate": b, "cast_count_delta": delta}
    return actors


def _representative_phases(rows, arms):
    phases = {}
    for row in rows:
        arm = row["方案"]
        if arm not in arms:
            continue
        if arm in phases:
            raise ValueError(f"duplicate segment row: {arm}")
        windows = {}
        for k, value in row.items():
            match = re.fullmatch(r"(\d+)[–-](\d+)", k)
            if match:
                start, end = map(int, match.groups())
                if (start, end) in windows or start >= end:
                    raise ValueError(f"invalid segment: {k}")
                windows[start, end] = _damage(value)
        keys = sorted(windows)
        if (not keys or keys[0][0] != 0 or any(x[1] != y[0] for x, y in zip(keys, keys[1:]))
                or sum(windows.values()) != _damage(row["总白字"])):
            raise ValueError(f"segments must partition reported white damage: {arm}")
        phases[arm] = windows
    if set(phases) != set(arms) or phases[arms[0]].keys() != phases[arms[1]].keys():
        raise ValueError("both arms need the same white-damage windows")
    a, b = (phases[arm] for arm in arms)
    return [{"seconds": list(k), "baseline": a[k], "candidate": b[k], "delta": b[k] - a[k]}
            for k in sorted(a)]


def compare_cycles(score_rows, baseline, candidate, *, tp_rows=None, phase_rows=None):
    """Compare two named columns of the wide paired-score CSV on every recorded seed pair.

    TP inputs are representative, keyed by an unambiguous actor label (or unit ID).
    An unrecorded actor stays missing. Window deltas do not explain paired score deltas.
    """
    arms = (baseline, candidate)
    if not all(arms) or baseline == candidate or {"战斗种子", "结算种子"}.intersection(arms):
        raise ValueError("select two distinct score columns")
    pairs = {}
    for row in score_rows:
        key = tuple(_integer(row[k], k) for k in ("战斗种子", "结算种子"))
        if key in pairs:
            raise ValueError(f"duplicate seed pair: {key}")
        pairs[key] = tuple(_damage(row[a]) for a in arms)
    if not pairs:
        raise ValueError("no paired score rows")
    trials = [{"battle_seed": key[0], "settlement_seed": key[1], "baseline": a, "candidate": b,
               "delta": b - a} for key, (a, b) in sorted(pairs.items())]
    score = {"metric": "first_blue", "pairs": len(pairs), "trials": trials,
             **{k: _stats([r[k] for r in trials]) for k in ("baseline", "candidate")},
             "delta": _effects([r["delta"] for r in trials])}
    actor_data = None if tp_rows is None else _representative_tp(tp_rows, arms)
    phases = None if phase_rows is None else _representative_phases(phase_rows, arms)
    return {"baseline": baseline, "candidate": candidate, "scoring": score,
            "representative_actor_tp": actor_data, "representative_white_by_window": phases,
            "extra_casts_with_lower_mean": None if actor_data is None else [
                role for role, v in actor_data.items()
                if (v["cast_count_delta"] or 0) > 0 and score["delta"]["mean"] < 0],
            "interpretation": "Compare whole-team first blue. Actor counts and per-window white damage "
                              "describe the representative replay only. Check eligibility and settings separately."}


_CASES = ("原配置原时序", "只改配置", "只改时序", "配置时序都改")


def build_timing_factorial(record):
    """Compute per-pair conditional effects of build and timing from a four-cell evidence JSON.

    cases[arm].paired rows begin with [battle_seed, settlement_seed, first_blue].
    The caller supplies controlled cells and a common draw count. Additional per-trial
    status fields are retained as supplied; no failed trial is silently dropped.
    """
    cells = []
    for arm in _CASES:
        rows = record["cases"][arm]["paired"]
        if not isinstance(rows, list) or not rows:
            raise ValueError(f"{arm} needs paired trials")
        indexed = {}
        for row in rows:
            if not isinstance(row, list) or len(row) < 3:
                raise ValueError(f"{arm}: expected two seeds and a score")
            key = tuple(_integer(s, "seed") for s in row[:2])
            if key in indexed:
                raise ValueError(f"{arm}: duplicate seed pair")
            indexed[key] = (_damage(row[2]), row[3:])
        if cells and indexed.keys() != cells[0].keys():
            raise ValueError(f"{arm}: mismatched seed pairs")
        cells.append(indexed)
    trials = []
    for key in sorted(cells[0]):
        a, b, c, d = (cell[key][0] for cell in cells)
        effects = {"build_at_original_timing": b - a, "build_at_new_timing": d - c,
                   "timing_at_original_build": c - a, "timing_at_new_build": d - b,
                   "joint": d - a, "interaction": d - c - b + a}
        trials.append({"battle_seed": key[0], "settlement_seed": key[1],
                       "first_blue": dict(zip(_CASES, (a, b, c, d))),
                       "source_status": {arm: cell[key][1] for arm, cell in zip(_CASES, cells)},
                       **effects})
    return {"metric": "first_blue", "pairs": len(trials), "trials": trials,
            "effects": {k: _effects([r[k] for r in trials]) for k in effects},
            "interpretation": "Conditional on the supplied four arms and seed pairs. An interaction "
                              "does not identify the responsible skill, target or hit."}


def _read(path):
    archive, sep, member = path.partition("!")
    if sep:
        with ZipFile(archive) as bundle:
            return bundle.read(member).decode("utf-8-sig")
    return Path(path).read_text(encoding="utf-8-sig")


def _csv(path):
    reader = csv.DictReader(io.StringIO(_read(path)))
    if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
        raise ValueError(f"missing or duplicate CSV headings in {path}")
    for row in reader:
        if None in row or None in row.values():
            raise ValueError(f"non-rectangular CSV row in {path}")
        yield row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    cmp = sub.add_parser("compare", help="compare two axes on the same paired-score rows")
    cmp.add_argument("scores", help="wide CSV with 战斗种子, 结算种子 and named first-blue columns")
    cmp.add_argument("baseline")
    cmp.add_argument("candidate")
    cmp.add_argument("--tp", help="representative actor TP/cast CSV")
    cmp.add_argument("--phases", help="representative white damage by disjoint time window CSV")
    fac = sub.add_parser("factorial", help="measure build × timing from a four-cell cases JSON")
    fac.add_argument("evidence")
    args = parser.parse_args(argv)
    try:
        if args.command == "factorial":
            result = build_timing_factorial(json.loads(_read(args.evidence)))
        else:
            result = compare_cycles(_csv(args.scores), args.baseline, args.candidate,
                                    tp_rows=_csv(args.tp) if args.tp else None,
                                    phase_rows=_csv(args.phases) if args.phases else None)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, ValueError, TypeError, KeyError, BadZipFile, csv.Error) as exc:
        parser.exit(1, f"cycle_tradeoff: {exc}\n")


if __name__ == "__main__":
    main()
