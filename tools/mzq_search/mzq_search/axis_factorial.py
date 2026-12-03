"""Measure the paired damage interaction of two disjoint manual UB input edits."""

import argparse
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
from statistics import mean

from .__main__ import read
from .operators import _engine_time
from .search_sim import Simulations


_ARMS = ("D0", "DA", "DB", "DAB")
_AXIS = "UBExecTimeList"


def _load(path):
    obj = read(path)
    if isinstance(obj, list) and len(obj) == 1:
        obj = obj[0]
    if not isinstance(obj, dict):
        raise ValueError(f"{path}: expected one /simulate request or a one-element array")
    return obj


def _manual(request):
    players = request.get("PlayerList")
    if not isinstance(players, list) or not 1 <= len(players) <= 5 or any(
        not isinstance(p, dict) or type(p.get("unitId")) is not int for p in players
    ) or len({p["unitId"] for p in players}) != len(players):
        raise ValueError("expected 1 to 5 distinct PlayerList units")
    for key in ("IsAutoMode", "IsSetMode", "IsSemanMode", "UseSequenceUB"):
        if request.get(key, False) is not False:
            raise ValueError(f"{key} must be off for a manual axis")
    toggles = request.get("SetToggles")
    if toggles is not None and (
        not isinstance(toggles, list) or len(toggles) != len(players) or any(t is not False for t in toggles)
    ):
        raise ValueError("SetToggles must be off for every player")
    semantic = request.get("SemanUBExecTimeList")
    if semantic is not None and (not isinstance(semantic, list) or any(row != [] for row in semantic)):
        raise ValueError("semantic UB commands cannot be used with this manual experiment")
    if request.get("EventControls") or request.get("SemanUBSequenceData"):
        raise ValueError("event or semantic controls cannot be combined with this manual experiment")
    if request.get("Settings") is not None and not isinstance(request["Settings"], dict):
        raise ValueError("Settings must be an object")
    seconds = request.get("BattleTime", 90)
    if type(seconds) is not int or not 1 <= seconds <= (2**31 - 1) // 60:
        raise ValueError("invalid BattleTime")
    return len(players), seconds * 60


def _slots(request, nplayers, limit):
    rows = request.get(_AXIS)
    if not isinstance(rows, list) or not nplayers <= len(rows) <= 6:
        raise ValueError("UBExecTimeList must contain every player lane and at most six rows")
    slots = {}
    for lane, row in enumerate(rows):
        if not isinstance(row, list) or (nplayers <= lane < 5 and row):
            raise ValueError("invalid manual UB lane")
        last = -1
        for ordinal, raw in enumerate(row):
            stamp = _engine_time(raw)
            if stamp >= limit:
                raise ValueError(f"lane {lane + 1}, operation {ordinal + 1}: outside battle duration")
            if stamp < last:
                raise ValueError(f"lane {lane + 1} changes operation order")
            slots[lane, ordinal] = stamp
            last = stamp
    return slots


def _check_moved(baseline, variant, changed):
    # An unchanged exact tie is replayed verbatim. For a moved command the input
    # must specify a unique slot, including in the synthesized AB and automatic lane.
    original_counts = Counter(baseline.values())
    new_counts = Counter(variant.values())
    for pos in changed:
        if original_counts[baseline[pos]] > 1 or new_counts[variant[pos]] > 1:
            raise ValueError(f"ambiguous same-frame slot at lane {pos[0] + 1}, operation {pos[1] + 1}")


def _conditions(request):
    return json.dumps({k: v for k, v in request.items() if k != _AXIS}, sort_keys=True, allow_nan=False)


def design_arms(baseline, only_a, only_b):
    """Return four requests and their one-based edit locations without rewriting input timestamps."""
    if not all(isinstance(q, dict) for q in (baseline, only_a, only_b)):
        raise ValueError("all arms must be request objects")
    players, limit = _manual(baseline)
    original = _slots(baseline, players, limit)
    shape = list(map(len, baseline[_AXIS]))
    conditions = _conditions(baseline)
    combined = deepcopy(baseline)
    edits, used = {}, set()
    for name, request in (("A", only_a), ("B", only_b)):
        if _conditions(request) != conditions:
            raise ValueError(f"{name} differs outside UBExecTimeList")
        slots = _slots(request, players, limit)
        if list(map(len, request[_AXIS])) != shape:
            raise ValueError(f"{name} changed lane or operation count")
        changed = {pos for pos in original if slots[pos] != original[pos]}
        edits[name] = []
        for (lane, ordinal), original_stamp in original.items():
            old, new = baseline[_AXIS][lane][ordinal], request[_AXIS][lane][ordinal]
            if old == new:
                continue
            if lane >= players:
                raise ValueError("only player operations may change; the sixth automatic lane stays fixed")
            if slots[lane, ordinal] == original_stamp:
                raise ValueError("changed timestamps collapse to the same MZQ float slot")
            edits[name].append({"lane": lane + 1, "ordinal": ordinal + 1,
                                "unitId": baseline["PlayerList"][lane]["unitId"], "from": old, "to": new})
            combined[_AXIS][lane][ordinal] = new
        if not changed or used & changed:
            raise ValueError(f"{name} has no effective edit or overlaps the other factor")
        _check_moved(original, slots, changed)
        used.update(changed)
    _check_moved(original, _slots(combined, players, limit), used)
    return (baseline, only_a, only_b, combined), edits


def run_factorial(baseline, only_a, only_b, seeds, endpoint):
    """Score the four fixed arms on each seed; no search, selection, or reranking."""
    seeds = list(seeds)
    if (not seeds or any(type(s) is not int or not -(2**31) <= s < 2**31 for s in seeds)
            or len(set(seeds)) != len(seeds)):
        raise ValueError("supply distinct signed 32-bit seeds")
    arms, edits = design_arms(baseline, only_a, only_b)
    sim = Simulations(endpoint, budget=4 * len(seeds))
    trials = []
    for seed in seeds:
        responses = sim.many([(arm, seed) for arm in arms])
        for r in responses:
            validation = r.get("Validation")
            invalid = isinstance(validation, dict) and validation.get("Checked") and validation.get("Ok") is not True
            aggregate = any(r.get(k) for k in ("ResultList", "BattleFramesList", "CurrentSeedList"))
            if invalid or aggregate or type(r.get("Result")) is not int or r["Result"] not in (0, 1, 2):
                raise RuntimeError(f"seed {seed}: failed or aggregate battle response")
            for key in ("PlayerList", "EnemyList", "TalentLevel", "TalentSkill", "TeamSkill"):
                if r.get(key) != responses[0].get(key):
                    raise RuntimeError(f"seed {seed}: engine returned different {key} across arms")
        damage = {name: r["OnceResult"]["currentDamage"] for name, r in zip(_ARMS, responses)}
        interaction = damage["DAB"] - damage["DA"] - damage["DB"] + damage["D0"]
        trials.append({"seed": seed, **damage, "interaction": interaction,
                       "player_ub_times_equal_to_D0": {
                           name: r["Stats"]["UBTime"] == responses[0]["Stats"]["UBTime"]
                           for name, r in zip(_ARMS[1:], responses[1:])
                       }})
    return {
        "metric": "OnceResult.currentDamage", "simulation_count": sim.used, "edits": edits,
        "trials": trials, "paired_means": {k: mean(t[k] for t in trials) for k in (*_ARMS, "interaction")},
        "interpretation": "DAB - DA - DB + D0 measures the damage interaction of these two input edits "
                          "on the listed seeds. It does not identify an underlying game mechanism.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "only_a", "only_b"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--seeds", required=True, nargs="+", type=int)
    parser.add_argument("--endpoint", default="http://127.0.0.1:8080")
    parser.add_argument("--out", type=Path, help="write a new report file (default: stdout)")
    args = parser.parse_args(argv)
    try:
        if args.out is not None and (args.out.exists() or args.out.is_symlink()):
            raise ValueError(f"output already exists: {args.out}")
        requests = [_load(path) for path in (args.baseline, args.only_a, args.only_b)]
        report = run_factorial(*requests, args.seeds, args.endpoint)
        payload = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
        if args.out is None:
            print(payload)
        else:
            with args.out.open("x", encoding="utf-8") as out:
                out.write(payload + "\n")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"axis_factorial: {exc}\n")


if __name__ == "__main__":
    main()
