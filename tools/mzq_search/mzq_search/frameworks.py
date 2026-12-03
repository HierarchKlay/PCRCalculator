"""Retrieve complete archived teams from pre-battle boss features."""

import argparse
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

FACETS = ("parts", "stats", "ub_actions", "main_actions", "target_counts", "description")
MODES = ("popular", "weakness", "mechanisms")


def clean_profile(raw):
    """Validate pre-battle fields and discard unrelated fields before matching."""
    profile = {k: raw[k] for k in ("encounter", "model", "month")}
    if not all(type(profile[k]) is int and profile[k] > 0 for k in ("encounter", "model")):
        raise ValueError("encounter and model require positive integer IDs")
    if not isinstance(profile["month"], str) or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", profile["month"]):
        raise ValueError("month must use YYYY-MM")
    profile["name"] = raw.get("name", str(profile["encounter"]))
    for k in ("weakness", *FACETS):
        tags = raw[k]
        if not isinstance(tags, list) or any(not isinstance(tag, str) or not tag for tag in tags):
            raise ValueError(f"{k} requires a list of nonempty strings")
        profile[k] = frozenset(tags)
    return profile


def jaccard(left, right):
    union = left | right
    return len(left & right) / len(union) if union else None


def affinity(target, donor, mode):
    if mode not in MODES:
        raise ValueError(f"unknown method {mode}")
    weak = jaccard(target["weakness"], donor["weakness"])
    similarities = {k: jaccard(target[k], donor[k]) for k in FACETS}
    observed = [v for v in similarities.values() if v is not None]
    weak_weight = 0.05 + 0.95 * (weak if weak is not None else 0)
    if mode == "popular":
        weight = 1.0
    elif mode == "weakness":
        weight = weak_weight
    else:
        weight = weak_weight * (0.25 + 0.75 * (sum(observed) / len(observed) if observed else 0))
    return weight, weak, similarities


def prepare(catalog):
    if catalog.get("schema") != 1:
        raise ValueError("expected a schema 1 framework catalog")
    profiles = {}
    for raw in catalog["profiles"]:
        p = clean_profile(raw)
        eid = p["encounter"]
        if eid in profiles:
            raise ValueError(f"duplicate encounter {eid}")
        profiles[eid] = p
    teams = defaultdict(set)
    for case in catalog["cases"]:
        eid, team = case["encounter"], case["team"]
        if eid not in profiles:
            raise ValueError(f"unknown encounter {eid}")
        if not isinstance(team, list) or any(type(uid) is not int or uid <= 0 for uid in team):
            raise ValueError("expected an array of positive integer unit IDs")
        if len(team) != 5 or len(set(team)) != 5:
            raise ValueError("expected five distinct unit IDs")
        teams[eid].add(tuple(sorted(team)))
    return profiles, teams


def retrieve(profiles, teams, target, mode="weakness", prior_only=True):
    """Exclude every occurrence of the target's model and optionally all non-prior months."""
    scores = defaultdict(list)
    units = defaultdict(list)
    generic = defaultdict(list)
    evidence = {}
    for eid, donor in sorted(profiles.items()):
        if donor["model"] == target["model"] or eid == target["encounter"]:
            continue
        if prior_only and donor["month"] >= target["month"]:
            continue
        if not teams.get(eid):
            continue
        weight, weak, facets = affinity(target, donor, mode)
        vote = weight / len(teams[eid])
        evidence[eid] = {
            "encounter": eid, "model": donor["model"], "month": donor["month"], "name": donor["name"],
            "vote": vote, "weakness_similarity": weak, "facet_similarity": facets,
        }
        for team in sorted(teams[eid]):
            scores[team].append((eid, vote))
            for uid in team:
                units[uid].append(vote)
                generic[uid].append(1 / len(teams[eid]))
    popularity = {uid: math.fsum(v) for uid, v in generic.items()}
    totals = {t: math.fsum(v for eid, v in rows) for t, rows in scores.items()}
    ties = {t: math.fsum(popularity[i] for i in t) for t in scores}
    order = sorted(scores, key=lambda t: (-round(totals[t], 12), -round(ties[t], 12), t))
    ranked = []
    for t in order:
        donors = sorted(scores[t], key=lambda item: (-item[1], item[0]))
        ranked.append({"team": list(t), "score": totals[t], "sources": [evidence[eid] for eid, _ in donors]})
    unit_scores = {uid: math.fsum(v) for uid, v in units.items()}
    ordered_units = sorted(units, key=lambda uid: (-round(unit_scores[uid], 12), -round(popularity[uid], 12), uid))
    return ranked, ordered_units


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path, help="private JSON of boss profiles and observed teams")
    select = parser.add_mutually_exclusive_group(required=True)
    select.add_argument("--encounter", type=int, help="query an encounter in the catalog")
    select.add_argument("--profile", type=Path, help="query a standalone boss profile JSON")
    parser.add_argument("--mode", choices=MODES, default="weakness")
    parser.add_argument("--retrospective", action="store_true", help="include donors from the same or later months")
    parser.add_argument("--explain", action="store_true", help="show shared and target-only tags for suggested donors")
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args(argv)
    try:
        if args.limit < 1:
            raise ValueError("limit must be positive")
        profiles, teams = prepare(json.loads(args.catalog.read_text(encoding="utf-8")))
        target = profiles[args.encounter] if args.profile is None else clean_profile(
            json.loads(args.profile.read_text(encoding="utf-8")))
        ranked, units = retrieve(profiles, teams, target, args.mode, prior_only=not args.retrospective)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    if args.explain:
        for row in ranked[:args.limit]:
            for source in row["sources"]:
                donor = profiles[source["encounter"]]
                source["tags"] = {
                    k: {"shared": sorted(target[k] & donor[k]), "target_only": sorted(target[k] - donor[k])}
                    for k in ("weakness", *FACETS)
                }
    print(json.dumps({"target": target["encounter"], "mode": args.mode, "candidate_count": len(ranked),
                      "teams": ranked[:args.limit], "unit_ranking": units[:args.limit]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
