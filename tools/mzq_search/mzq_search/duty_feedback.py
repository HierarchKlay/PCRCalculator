"""Use failed, roster-specific replay checks to propose and audit one-member substitutions."""

from .party_frameworks import BUILD_THRESHOLDS
from .replay_checks import evaluate_replay_checks, validate_replay_checks


def _ids(values, field):
    if (not isinstance(values, list)
            or any(type(value) is not int or value <= 0 for value in values)
            or len(set(values)) != len(values)):
        raise ValueError(f"{field} must be an array of distinct positive unit IDs")
    return set(values)


def validate_duties(spec):
    if (not isinstance(spec, dict) or set(spec) != {"schema", "duties"}
            or type(spec["schema"]) is not int or spec["schema"] != 1
            or not isinstance(spec["duties"], list) or not spec["duties"]):
        raise ValueError("expected a schema 1 duty catalog with nonempty duties")
    names = set()
    for duty in spec["duties"]:
        if not isinstance(duty, dict) or set(duty) - {"name", "requires", "enemy_ids", "providers"}:
            raise ValueError("unknown duty field or invalid duty object")
        name = duty.get("name")
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError("duty names must be unique nonempty strings")
        names.add(name)
        _ids(duty.get("requires", []), "requires")
        _ids(duty.get("enemy_ids", []), "enemy_ids")
        providers = duty.get("providers")
        if not isinstance(providers, list) or not providers:
            raise ValueError("a duty needs at least one provider")
        units = []
        for p in providers:
            if not isinstance(p, dict) or set(p) - {"unit", "check", "min_build"}:
                raise ValueError("unknown field or invalid provider")
            units.append(p.get("unit"))
            check = p.get("check")
            if not isinstance(check, dict) or "name" in check:
                raise ValueError("provider check must be a replay check without a name")
            validate_replay_checks({"checks": [dict(name=name, **check)]})
            event = check["event"]
            if p.get("unit") not in (event.get("source_unit_id"), event.get("target_unit_id")):
                raise ValueError("each check.event must identify its provider as source_unit_id or target_unit_id")
            bounds = p.get("min_build", {})
            if (not isinstance(bounds, dict) or set(bounds) - BUILD_THRESHOLDS
                    or any(type(v) is not int or v < 0 for v in bounds.values())):
                raise ValueError("invalid provider min_build")
        _ids(units, "providers")


def _qualified(provider, units):
    player = units.get(provider["unit"])
    return player is not None and all(
        type(player.get(key)) is int and player[key] >= value
        for key, value in provider.get("min_build", {}).items()
    )


def observe_duties(spec, trace, units):
    """An alternative provider suffices. Unobserved channels and missing providers never fire a swap."""
    team = {row["unitId"] for row in trace["PlayerList"]}
    enemies = {row.get("unitId") for row in trace.get("EnemyList") or ()}
    result = []
    for duty in spec["duties"]:
        checks = []
        status, reason = "not_applicable", None
        if not set(duty.get("requires", ())) <= team:
            reason = "missing_required_teammate"
        elif duty.get("enemy_ids") and not enemies:
            status, reason = "unknown", "unobserved_enemy_roster"
        elif not set(duty.get("enemy_ids", ())) <= enemies:
            reason = "different_encounter"
        else:
            for p in duty["providers"]:
                if p["unit"] not in team or not _qualified(p, units):
                    continue
                check = dict(name=duty["name"], **p["check"])
                verdict, = evaluate_replay_checks(trace, {"checks": [check]})
                checks.append(dict(unit=p["unit"], **verdict))
            states = {row["status"] for row in checks}
            if "pass" in states:
                status = "pass"
            elif "unknown" in states:
                status = "unknown"
            elif states:
                status = "fail"
            else:
                reason = "no_declared_qualified_provider"
        result.append(dict(name=duty["name"], status=status, reason=reason, providers=checks))
    return result


def repair_swaps(spec, observations, parents, space, seen, limit):
    """Rank direct repairs ahead of the ordinary sampler, which still owns separate seats."""
    if limit <= 0:
        return []
    proposed = []
    occupied = set(seen)
    by_name = {duty["name"]: duty for duty in spec["duties"]}
    for team in parents:
        for observed in observations[team]["duties"]:
            if observed["status"] != "fail":
                continue
            duty = by_name[observed["name"]]
            for donor in observed["providers"]:
                outgoing = donor["unit"]
                if outgoing in duty.get("requires", ()) or outgoing in space.locked:
                    continue
                for p in duty["providers"]:
                    incoming = p["unit"]
                    if incoming in team or not _qualified(p, space.units):
                        continue
                    child = tuple(sorted(set(team).difference([outgoing]) | {incoming}))
                    if child in occupied or not space._feasible(child):
                        continue
                    occupied.add(child)
                    proposed.append(dict(parent=team, child=child, duty=duty["name"],
                                         removed=outgoing, added=incoming))
                    if len(proposed) >= limit:
                        return proposed
    return proposed
