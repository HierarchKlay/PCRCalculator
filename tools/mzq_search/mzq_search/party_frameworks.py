"""Compose five-unit teams from private, boss-specific role and compatibility evidence."""

import argparse
import heapq
import json
import math
from itertools import zip_longest
from pathlib import Path

from .roster import RosterSpace

BUILD_THRESHOLDS = {"level", "rarity", "rank", "uniqueEqLv", "uniqueEq2Lv"}


def _array(value, label):
    if not isinstance(value, list):
        raise ValueError(f"{label} must be an array")
    return value


def _name(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} requires a nonempty string")
    return value


def _uid(value):
    if type(value) is not int or value <= 0:
        raise ValueError("unit IDs must be positive integers")
    return value


def _tags(values):
    return {_name(x, "boss tag") for x in _array(values, "boss tags")}


def _read(raw, players):
    if not isinstance(raw, dict):
        raise ValueError("framework must be an object")
    name = _name(raw.get("id"), "framework id")
    roles = {}
    for role in _array(raw.get("roles"), "roles"):
        if not isinstance(role, dict):
            raise ValueError("role must be an object")
        label = _name(role.get("id"), "role id")
        need = role.get("min", 1)
        if label in roles or type(need) is not int or not 0 <= need <= 5:
            raise ValueError("roles require a unique id and min between zero and five")
        pool = {}
        seen = set()
        for item in _array(role.get("candidates"), "role candidates"):
            if not isinstance(item, dict):
                raise ValueError("candidate must be an object")
            uid = _uid(item.get("unit"))
            weight = item.get("weight", 1)
            if uid in seen or type(weight) not in (int, float) or not math.isfinite(weight) or weight < 0:
                raise ValueError("each role needs unique candidates with finite nonnegative weights")
            seen.add(uid)
            evidence = item.get("evidence", "")
            if not isinstance(evidence, str):
                raise ValueError("candidate evidence must be a string")
            bounds = item.get("min_build", {})
            if not isinstance(bounds, dict) or set(bounds) - BUILD_THRESHOLDS:
                raise ValueError("unknown min_build field or invalid threshold object")
            if any(type(v) is not int or v < 0 for v in bounds.values()):
                raise ValueError("min_build thresholds must be nonnegative integers")
            player = players.get(uid, {})
            if all(type(player.get(k)) is int and player[k] >= v for k, v in bounds.items()):
                pool[uid] = dict(unit=uid, weight=weight, evidence=evidence)
                if bounds:
                    pool[uid]["min_build"] = dict(bounds)
        roles[label] = (need, pool)
    if not roles:
        raise ValueError("a framework needs at least one role")
    incompatible = []
    for pair in _array(raw.get("incompatible", []), "incompatible"):
        pair = _array(pair, "incompatible pair")
        if len(pair) != 2 or len(set(map(_uid, pair))) != 2:
            raise ValueError("an incompatible pair needs two different units")
        incompatible.append(frozenset(pair))
    links = []
    for link in _array(raw.get("requires_any", []), "requires_any"):
        if not isinstance(link, dict):
            raise ValueError("requires_any entry must be an object")
        uid = _uid(link.get("unit"))
        partners = frozenset(_uid(x) for x in _array(link.get("partners"), "partners"))
        if not partners or uid in partners:
            raise ValueError("requires_any needs partners other than the trigger unit")
        links.append((uid, partners))
    return name, _tags(raw.get("required_boss_tags", [])), roles, incompatible, links


def _best(name, roles, incompatible, links, space, limit):
    """Top K by exhaustive combination search with admissible role/strength bounds."""
    weights = [{uid: row["weight"] for uid, row in pool.items()} for need, pool in roles.values()]
    minima = [need for need, pool in roles.values()]
    caps = [max(1, need) for need in minima]
    # A retained or locked member may be present without a documented role.
    documented = {uid for pool in weights for uid in pool}
    ref = set(space.reference)
    eligible = (documented | ref | space.locked) & space.eligible
    if len(eligible) < 5:
        return []
    strength = {uid: max((pool.get(uid, 0) for pool in weights), default=0) for uid in eligible}
    units = sorted(eligible - space.locked, key=lambda u: (-sum(w.get(u, 0) for w in weights), u))
    # Each suffix stores only as many top providers as a team can accommodate.
    role_suffix = [[()] * len(weights) for _ in range(len(units) + 1)]
    strength_suffix = [()] * (len(units) + 1)
    smallest = [()] * (len(units) + 1)
    for j in reversed(range(len(units))):
        uid = units[j]
        strength_suffix[j] = tuple(sorted((*strength_suffix[j + 1], strength[uid]), reverse=True)[:5])
        smallest[j] = tuple(sorted((*smallest[j + 1], uid))[:5])
        for i, w in enumerate(weights):
            vals = role_suffix[j + 1][i]
            if uid in w:
                vals = tuple(sorted((*vals, w[uid]), reverse=True)[:caps[i]])
            role_suffix[j][i] = vals
    position = {u: j for j, u in enumerate(units)}
    incompatible_by_unit = {u: set() for u in eligible}
    for pair in incompatible:
        a, b = pair
        if a in eligible and b in eligible:
            incompatible_by_unit[a].add(b)
            incompatible_by_unit[b].add(a)
    best = []
    def visit(j, chosen):
        slots = 5 - len(chosen)
        if len(units) - j < slots:
            return
        if any(u in chosen and not (chosen & partners) and
               not any(position.get(v, -1) >= j for v in partners)
               for u, partners in links):
            return
        n_out = len(chosen - ref)
        min_swaps = n_out + max(0, slots - sum(position.get(u, -1) >= j for u in ref))
        if min_swaps > space.max_swaps:
            return
        parts = []
        for i, pool in enumerate(weights):
            reachable = [pool[u] for u in chosen if u in pool]
            reachable.extend(role_suffix[j][i][:slots])
            if len(reachable) < minima[i]:
                return
            parts.extend(sorted(reachable, reverse=True)[:caps[i]])
        score = math.fsum(parts)
        sum_strength = math.fsum([strength[u] for u in chosen] + list(strength_suffix[j][:slots]))
        first = sorted((*chosen, *smallest[j][:slots]))
        rank = (score, sum_strength, -min_swaps, tuple(-u for u in first))
        if len(best) == limit and rank <= best[0]:
            return
        if not slots:
            if any(u in chosen and not chosen & targets for u, targets in links):
                return
            if len(best) < limit:
                heapq.heappush(best, rank)
            else:
                heapq.heapreplace(best, rank)
            return
        for k in range(j, len(units) - slots + 1):
            uid = units[k]
            if not incompatible_by_unit[uid] & chosen:
                visit(k + 1, chosen | {uid})

    if not any(pair <= space.locked for pair in incompatible):
        visit(0, space.locked)
    result = []
    for score, _, _, negative_ids in sorted(best, reverse=True):
        team = [-v for v in negative_ids]
        assignments = []
        for label, (need, pool) in roles.items():
            providers = sorted((pool[u] for u in team if u in pool), key=lambda p: (-p["weight"], p["unit"]))
            assignments.append(dict(role=label, min=need, providers=providers))
        row = dict(team=team, framework=name, score=score, roles=assignments,
                   partners=[dict(unit=u, present=sorted(set(team) & group))
                             for u, group in links if u in team])
        if ref:
            row.update(added=sorted(set(team) - ref), removed=sorted(ref - set(team)))
        result.append(row)
    return result


def compose(catalog, space, limit, boss_tags=()):
    """Interleave the best distinct teams per matching framework in declared framework order.

    Only available, documented additions can enter a team (explicit account locks are honored).
    Different frameworks use independent evidence weights; cross-framework ranks never sum them.
    """
    if not isinstance(catalog, dict) or type(catalog.get("schema")) is not int or catalog["schema"] != 1:
        raise ValueError("expected a schema 1 party framework catalog")
    if type(limit) is not int or limit < 0:
        raise ValueError("limit must be a nonnegative integer")
    if not isinstance(boss_tags, (list, tuple, set, frozenset)):
        raise ValueError("boss_tags must be a collection of strings")
    tags = _tags(list(boss_tags))
    ids, groups = set(), []
    for raw in _array(catalog.get("frameworks"), "frameworks"):
        name, required, roles, incompatible, links = _read(raw, space.units)
        if name in ids:
            raise ValueError(f"duplicate framework {name}")
        ids.add(name)
        if required <= tags and limit:
            groups.append(_best(name, roles, incompatible, links, space, limit))
    seen, result = set(), []
    for group in zip_longest(*groups):
        for row in group:
            if row is not None and tuple(row["team"]) not in seen:
                seen.add(tuple(row["team"]))
                result.append(row)
                if len(result) == limit:
                    return result
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("catalog", type=Path)
    p.add_argument("--pool", type=Path, required=True, help="JSON array of unit IDs or player objects")
    p.add_argument("--reference", type=int, nargs=5)
    p.add_argument("--swaps", type=int, help="maximum substitutions from reference (default one)")
    p.add_argument("--lock", action="append", type=int, default=[])
    p.add_argument("--exclude", action="append", type=int, default=[])
    p.add_argument("--boss-tag", action="append", default=[])
    p.add_argument("--limit", type=int, default=10)
    args = p.parse_args(argv)
    try:
        pool = _array(json.loads(args.pool.read_text(encoding="utf-8-sig")), "account pool")
        players = [dict(unitId=u) if type(u) is int else u for u in pool]
        if any(not isinstance(u, dict) for u in players):
            raise ValueError("pool requires unit IDs or player objects")
        radius = 1 if args.reference and args.swaps is None else args.swaps
        space = RosterSpace(players, args.reference or (), args.lock, args.exclude, radius)
        catalog = json.loads(args.catalog.read_text(encoding="utf-8-sig"))
        proposals = compose(catalog, space, args.limit, boss_tags=args.boss_tag)
    except (ValueError, OSError) as exc:
        p.error(str(exc))
    print(json.dumps(proposals, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
