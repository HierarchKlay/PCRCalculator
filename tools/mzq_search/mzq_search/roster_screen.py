"""Choose rosters for manual tuning from one fixed-seed, all-SET screen.

Usage: python -m mzq_search.roster_screen screen.csv --keep 24 --per-stratum 2 \
    --end-frame 5399 --protect 2/7/9/13/18 --explore-per-stratum 1

CSV: unit_ids,stratum,raw_damage,end_frame,battle_seed. unit_ids is five
slash-separated positive IDs in battle order. The Chinese all-SET export is
also recognized. For CSV without recorded seed use --battle-seed. Supply one
encounter, engine/data version, account template per unit and control policy
per file. The export alone cannot verify these conditions. A stratum may be
an attribute count, a role combination or another label supplied by the user.
"""
import argparse
import csv
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re


def _ids(value):
    try:
        ids = tuple(int(x) for x in value.split("/"))
    except (AttributeError, ValueError) as exc:
        raise ValueError("expected five slash-separated integer unit IDs") from exc
    if len(ids) != 5 or min(ids) <= 0 or len(set(ids)) != 5:
        raise ValueError("expected five distinct positive unit IDs")
    return ids


_COLUMNS = {
    "team": ("unit_ids", "角色ID（前到后）"),
    "group": ("stratum", "光人数"),
    "raw": ("raw_damage", "90秒或提前结束白字"),
    "end": ("end_frame", "实际终帧"),
}


def shortlist(stream, *, keep, end_frame, per_stratum=1, explore_per_stratum=0,
              explore_seed=0, protect=(), battle_seed=None):
    """Return a fixed-budget next-stage queue. Never interpret early end as death."""
    for name, value, lower in (("keep", keep, 1), ("end_frame", end_frame, 0),
                               ("per_stratum", per_stratum, 0),
                               ("explore_per_stratum", explore_per_stratum, 0)):
        if type(value) is not int or value < lower:
            raise ValueError(f"{name} must be an integer >= {lower}")
    if type(explore_seed) is not int or (battle_seed is not None and type(battle_seed) is not int):
        raise ValueError("seeds must be integers")
    reader = csv.DictReader(stream)
    fields = reader.fieldnames or []
    if len(set(fields)) != len(fields):
        raise ValueError("duplicate CSV headers")
    columns = {}
    for key, aliases in _COLUMNS.items():
        mapped = [field for field in fields if field in aliases]
        if len(mapped) != 1:
            raise ValueError(f"expected one column for {aliases[0]}")
        columns[key] = mapped[0]
    observed_seeds = set() if battle_seed is None else {battle_seed}
    for field in fields:
        match = re.fullmatch(r"白字排名（种子(-?[0-9]+)）", field)
        if match:
            observed_seeds.add(int(match[1]))
    teams = {}
    for line in reader:
        try:
            if None in line or any(value is None for value in line.values()):
                raise ValueError("wrong number of CSV fields")
            ids = _ids(line[columns["team"]])
            key = tuple(sorted(ids))
            if key in teams:
                raise ValueError("duplicate roster membership (different builds need separate screens)")
            group = line[columns["group"]].strip()
            raw, end = int(line[columns["raw"]]), int(line[columns["end"]])
            if not group or raw < 0 or not 0 <= end <= end_frame:
                raise ValueError("invalid stratum, raw damage or end frame")
            if "battle_seed" in fields:
                observed_seeds.add(int(line["battle_seed"]))
        except ValueError as exc:
            raise ValueError(f"CSV line {reader.line_num}: {exc}") from exc
        teams[key] = dict(unit_ids=list(ids), stratum=group, raw_damage=raw, end_frame=end,
                          reached_end_frame=end == end_frame)
    if not teams:
        raise ValueError("empty roster screen")
    if len(observed_seeds) != 1:
        raise ValueError("expected a single battle seed; declare --battle-seed if absent")
    ranked = sorted(teams, key=lambda k: (-teams[k]["raw_damage"], k))
    groups = defaultdict(list)
    for rank, key in enumerate(ranked, 1):
        row = teams[key]
        group = groups[row["stratum"]]
        group.append(key)
        row.update(screen_rank=rank, stratum_rank=len(group))

    chosen = {}
    counts = Counter()

    def take(key, reason):
        if key not in chosen:
            chosen[key] = reason
            counts[teams[key]["stratum"]] += 1

    for spelling in protect:
        key = tuple(sorted(_ids(spelling)))
        if key not in teams:
            raise ValueError(f"protected roster absent from screen: {spelling}")
        take(key, "protected")
    # A weak but repairable protected team should not displace its stratum's
    # leading control. Overlap among roles still costs only one roster slot.
    for members in groups.values():
        for key in members[:per_stratum]:
            take(key, "stratum_score")
    if explore_per_stratum:
        def lottery(key):
            # Stable when CSV order changes. This is a search seed, not a battle seed.
            return hashlib.sha256(f"{explore_seed}/{key}".encode()).digest()

        for members in groups.values():
            remaining = (key for key in members if key not in chosen)
            for key in sorted(remaining, key=lottery)[:explore_per_stratum]:
                take(key, "stratum_exploration")
    if len(chosen) > keep:
        raise ValueError(f"reservations need {len(chosen)} distinct teams, budget is {keep}")
    for key in ranked:
        if len(chosen) >= keep:
            break
        take(key, "overall_score")

    return {
        "stage": "all_SET_roster_screen", "metric": "raw_damage", "battle_seed": observed_seeds.pop(),
        "end_frame": end_frame, "budget": keep, "screened": len(teams), "shortlisted": len(chosen),
        "policy": {"per_stratum": per_stratum, "explore_per_stratum": explore_per_stratum,
                   "explore_seed": explore_seed},
        "strata": {g: {"screened": len(m), "shortlisted": counts[g],
                       "reached_end_frame": sum(teams[k]["reached_end_frame"] for k in m)}
                   for g, m in sorted(groups.items())},
        "candidates": [dict(teams[k], selection_reason=chosen[k]) for k in ranked if k in chosen],
        "interpretation": "Priorities for manual tuning on the same account and encounter. "
                          "Raw damage in a SET screen does not rank tuned first-blue damage. "
                          "Ending at the limit does not establish survival; early end cause is unknown.",
    }


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("csv", type=Path)
    p.add_argument("--keep", type=int, required=True, help="maximum teams to advance")
    p.add_argument("--end-frame", type=int, required=True, help="last valid frame for this battle")
    p.add_argument("--battle-seed", type=int, help="declare or cross-check the one simulation seed")
    p.add_argument("--per-stratum", type=int, default=1, help="reserve the top N screen scores of each stratum, including protected overlaps")
    p.add_argument("--protect", action="append", default=[], help="advance this roster, e.g. 1/2/3/4/5")
    p.add_argument("--explore-per-stratum", type=int, default=0,
                   help="reserve this many more teams per stratum independent of score")
    p.add_argument("--explore-seed", type=int, default=0)
    p.add_argument("--out", type=Path, help="new output file; defaults to stdout")
    args = p.parse_args(argv)
    try:
        with args.csv.open(encoding="utf-8-sig", newline="") as handle:
            report = shortlist(handle, **{k: v for k, v in vars(args).items() if k not in ("out", "csv")})
        payload = json.dumps(report, indent=2, ensure_ascii=False)
        if args.out is None:
            print(payload)
        else:
            with args.out.open("x", encoding="utf-8") as target:
                print(payload, file=target)
    except (OSError, ValueError, csv.Error) as exc:
        p.exit(1, f"roster_screen: {exc}\n")


if __name__ == "__main__":
    main()
