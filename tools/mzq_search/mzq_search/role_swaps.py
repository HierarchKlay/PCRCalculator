"""Prioritize simulated swaps using actual battle windows and catalogued skill mechanisms.

Overlap is observational. An action with compatible semantics still has to reach the
correct target, at the right time and strength, in a new simulation.
"""

from collections import defaultdict
from statistics import median

from .trace_intervals import buff_end_exclusive


def _effects(unit):
    return [(skill, effect) for skill in unit.get("skills", ()) for effect in skill.get("effects", ())]


def _catalog(profiles):
    return {int(uid): _effects(unit) for uid, unit in profiles["units"].items()}


def _token(effect):
    return effect.get("kind"), effect.get("direction"), effect.get("target_side")


def _physical(hit):
    return {"ATK": True, "MGC": False, "MAGIC": False, "MAGIC_STR": False}.get(hit.get("DamageTypeName"))


def _attack_stats(physical):
    if physical is None:
        return set(), set()
    prefix = "PHYSICAL" if physical else "MAGIC"
    return (
        {"ATK" if physical else "MAGIC_STR", prefix + "_CRITICAL", prefix + "_CRITICAL_DAMAGE_RATE"},
        {"DEF" if physical else "MAGIC_DEF", "RECEIVE_CRITICAL_DAMAGE_RATE"},
    )


def _hit_windows(hits, players, boss):
    """Aggregate simultaneous multihits. One low-HP window and up to three distinct burst windows."""
    groups = {}
    for hit in hits:
        amount = hit.get("Damage", 0)
        if amount <= 0 or hit.get("Frame") is None:
            continue
        source, target = hit.get("SourceUnitId"), hit.get("TargetUnitId")
        incoming = target in players and source not in players
        outgoing = source in players and target not in players and (not boss or target == boss)
        if not incoming and not outgoing:
            continue
        key = (hit["Frame"], source, target, _physical(hit))
        previous = groups.setdefault(key, [0, None, False])
        previous[0] += amount
        previous[2] |= hit.get("IsCritical") is True
        remaining = hit.get("RemainingHp")
        if remaining is not None:
            previous[1] = min(previous[1], remaining) if previous[1] is not None else remaining
    threats = [(key, val) for key, val in groups.items() if key[2] in players and val[1] is not None]
    if threats:
        # First death, otherwise the smallest post-hit HP margin relative to incoming damage.
        dead = [row for row in threats if row[1][1] <= 0]
        threat = (
            min(dead, key=lambda r: r[0][0]) if dead else min(threats, key=lambda r: r[1][1] / r[1][0])
        )
        yield "incoming", threat[0], threat[1][2]
    seen = set()
    for key, value in sorted(groups.items(), key=lambda row: -row[1][0]):
        frame, source, target, physical = key
        if source not in players or (source, frame // 60) in seen:
            continue
        seen.add((source, frame // 60))
        yield "burst", key, value[2]
        if len(seen) == 3:
            break


def critical_roles(response, profiles):
    """Extract per-caster weighted hypotheses with runtime time, skill, target and observed interval."""
    catalog = _catalog(profiles)
    players = [p["unitId"] for p in response["PlayerList"]]
    boss = next((e["unitId"] for e in response.get("EnemyList", ()) if e.get("unitId")), None)
    stats = response.get("Stats") or {}
    rows = {}

    def note(source, skill, action, kind, direction, side, target, when, start, end, weight, reason):
        key = (source, kind, direction, side, reason)
        if key not in rows or rows[key]["weight"] < weight:
            rows[key] = dict(
                source_id=source,
                skill_id=skill,
                action_id=action,
                kind=kind,
                direction=direction,
                target_side=side,
                target_id=target,
                frame=when,
                event_start=start,
                event_end=end,
                weight=weight,
                reason=reason,
            )

    buffs = [e for e in stats.get("BuffDebuffEvents") or () if e.get("SourceUnitId") in players]
    for window, (frame, attacker, victim, physical), critical_hit in _hit_windows(
        stats.get("HitTraceEvents") or (), players, boss
    ):
        boosted, broken = _attack_stats(physical)
        if window == "burst":
            if physical is not None:
                note(
                    attacker,
                    0,
                    0,
                    "DAMAGE_PHYSICAL" if physical else "DAMAGE_MAGIC",
                    "apply",
                    "enemy",
                    victim,
                    frame,
                    frame,
                    frame,
                    1.0,
                    "damage-burst",
                )
        for e in buffs:
            kind = e.get("BuffParamKindName")
            if not critical_hit and kind in (
                "RECEIVE_CRITICAL_DAMAGE_RATE",
                "PHYSICAL_CRITICAL_DAMAGE_RATE",
                "MAGIC_CRITICAL_DAMAGE_RATE",
            ):
                continue
            src, target = e["SourceUnitId"], e["TargetUnitId"]
            direction = "up" if e["IsBuff"] else "down"
            allowed = False
            if window == "incoming":
                allowed = (target == attacker and direction == "down" and kind in boosted) or (
                    target == victim
                    and direction == "up"
                    and (
                        kind in broken - {"RECEIVE_CRITICAL_DAMAGE_RATE"}
                        or "BARRIER" in (kind or "")
                        or "DAMAGE_CUT" in (kind or "")
                    )
                )
            else:
                allowed = (target == attacker and direction == "up" and kind in boosted) or (
                    target == victim and direction == "down" and kind in broken
                    # The engine encodes susceptibility to critical damage as a negative resistance modifier.
                )
            start = e.get("StartFrame")
            effective_end = buff_end_exclusive(e, response.get("BattleFrames"))
            if start is None or effective_end is None:
                continue
            end = e["EndFrame"]
            active = start < frame < effective_end
            near_expiration = (
                window == "incoming" and end >= 0 and 0 <= frame - end <= 90 and start < frame
            )
            if not allowed or not (active or near_expiration):
                continue
            side = "enemy" if target not in players else ("self" if target == src else "ally")
            # An observed self-hit by a group buff keeps its actual catalogue targeting semantics.
            actual_effect = next(
                (
                    x
                    for _, x in catalog.get(src, ())
                    if x.get("action_id") == e.get("ActionId")
                    and x.get("kind") == kind
                    and x.get("target_side") in ("self", "ally", "enemy")
                ),
                None,
            )
            if actual_effect:
                side = actual_effect["target_side"]
            reason = "protect-hit" if window == "incoming" else "support-burst"
            weight = 4.0 if window == "incoming" else 1.7
            if not active:
                # Without an intra-frame ordinal, expiry on the hit frame may be before or after it.
                reason, weight = (
                    ("protection-expired", 2.8) if end < frame else ("protection-boundary", 1.4)
                )
            note(
                src,
                e.get("SkillId"),
                e.get("ActionId"),
                kind,
                direction,
                side,
                target,
                frame,
                start,
                end,
                weight,
                reason,
            )

    for e in stats.get("TpChangeEvents") or ():
        source, target = e.get("SourceUnitId"), e.get("TargetUnitId")
        if (
            source not in players
            or target not in players
            or not e.get("CrossedReady")
            or e.get("AppliedDelta", 0) <= 0
        ):
            continue
        if e.get("SetEnergyTypeName") != "BY_CHANGE_ENERGY":
            continue
        # Engine may credit version passives to the acting unit. Only attach skill TP
        # when an active, identifiable action for that skill has this mechanism.
        for skill, effect in catalog.get(source, ()):
            if (
                skill["skill_id"] != e.get("SkillId")
                or effect.get("kind") != "TP"
                or effect.get("direction") != "up"
            ):
                continue
            side = effect.get("target_side")
            if side not in ("ally", "self") or (side == "self" and source != target):
                continue
            f = e["Frame"]
            note(
                source,
                e["SkillId"],
                effect["action_id"],
                "TP",
                "up",
                side,
                target,
                f,
                f,
                f,
                2.4,
                "skill-tp-ready",
            )

    # Summon control may have no hit/ailment record. Correlation with a break in
    # the enemy's usual support cadence is labelled separately, with lower weight.
    support = defaultdict(set)
    for e in stats.get("BuffDebuffEvents") or ():
        if (
            boss
            and e.get("TargetUnitId") == boss
            and e.get("SourceUnitId") not in players
            and e.get("SourceUnitId") != boss
            and e.get("IsBuff")
        ):
            support[e["SourceUnitId"], e.get("SkillId")].add(e["StartFrame"])
    for (unit, _), times in support.items():
        frames = sorted(times)
        gaps = [right - left for left, right in zip(frames, frames[1:])]
        if len(gaps) < 3:
            continue
        period = median(gaps)
        for left, right in zip(frames, frames[1:]):
            if right - left < 2.5 * period:
                continue
            for cast in stats.get("SkillExecEvents") or ():
                src = cast.get("UnitId")
                if src not in players or not (left <= cast["StartFrame"] <= left + period):
                    continue
                for skill, effect in catalog.get(src, ()):
                    if (
                        skill["skill_id"] == cast.get("SkillId")
                        and (effect.get("kind") or "").startswith("CONTROL_")
                        and effect.get("target_side") == "enemy"
                    ):
                        note(
                            src,
                            skill["skill_id"],
                            effect["action_id"],
                            effect["kind"],
                            effect["direction"],
                            "enemy",
                            unit,
                            cast["StartFrame"],
                            left,
                            right,
                            0.6,
                            "control-cast-near-support-gap",
                        )
    delivered = defaultdict(set)
    actual_values = {}
    for e in buffs:
        marker = e["SourceUnitId"], e.get("SkillId"), e.get("ActionId"), e["StartFrame"]
        delivered[marker].add(e["TargetUnitId"])
        actual_values[(*marker, e["TargetUnitId"])] = e.get("Value")
    for row in rows.values():
        marker = row["source_id"], row["skill_id"], row["action_id"], row["event_start"]
        row["observed_target_ids"] = sorted(delivered.get(marker, ()))
        row["observed_value"] = actual_values.get((*marker, row["target_id"]))
        row["donor_effect"] = next(
            (
                _effect_facts(skill, effect)
                for skill, effect in catalog.get(row["source_id"], ())
                if effect["action_id"] == row["action_id"] and skill["skill_id"] == row["skill_id"]
            ),
            {},
        )
    return sorted(rows.values(), key=lambda row: (-row["weight"], row["frame"], row["source_id"]))


def _effect_facts(skill, effect):
    fields = (
        "kind",
        "direction",
        "target_side",
        "target_type",
        "target_area",
        "target_count",
        "target_range",
        "target_number",
        "duration_seconds",
        "base_magnitude",
        "magnitude_mode",
        "delivery",
        "tick_seconds",
    )
    return {
        **{k: effect.get(k) for k in fields},
        "slot": skill["slot"],
        "skill_id": skill["skill_id"],
        "action_id": effect["action_id"],
        "variant": skill.get("variant"),
        "conditional": bool(skill.get("conditional")),
    }


def _match_quality(req, offer):
    warnings = []
    quality = 1.0
    if offer["conditional"]:
        quality *= 0.65
        warnings.append("conditional-skill")
    count = len(req.get("observed_target_ids", ()))
    max_count = offer.get("target_count")
    if count > 1 and isinstance(max_count, int) and 0 < max_count < count:
        # Only the named victim/attacker is required by this event. Other co-targets
        # may matter to later state; warn and partially penalize, never veto the team.
        quality *= 0.5 + 0.5 * max_count / count
        warnings.append("fewer-targets-than-observed")
    donor = req.get("donor_effect", {})
    if count > 1 and (not isinstance(max_count, int) or max_count <= 0):
        warnings.append("target-count-unverified")
    if offer.get("delivery") != donor.get("delivery"):
        warnings.append("different-or-unknown-delivery")
    if offer.get("slot") != donor.get("slot") and donor.get("slot"):
        warnings.append("skill-slot-differs")
    if any(offer.get(k) is None for k in ("target_area", "target_range")) and count > 1:
        warnings.append("target-area-or-range-unverified")
    for k in ("target_area", "target_type", "target_range", "target_number"):
        if donor.get(k) is not None and offer.get(k) is not None and donor[k] != offer[k]:
            warnings.append(k.replace("_", "-") + "-differs")
    if "target-type-differs" in warnings or "target-number-differs" in warnings:
        quality *= 0.9
    duration = offer.get("duration_seconds")
    if duration is not None and req["reason"] in ("protect-hit", "support-burst", "protection-expired"):
        needed = (req["frame"] - req["event_start"]) / 60
        if needed > 0 and 0 < duration < needed:
            quality *= max(0.35, duration / needed)
            warnings.append("cannot-cover-from-observed-start")
    have, need = offer.get("base_magnitude"), donor.get("base_magnitude")
    # A state modifier, passive or stack may alter the resolved effect. This is a
    # caveat about a substitution and is not itself evidence the candidate fails.
    realized = req.get("observed_value")
    if (
        donor.get("magnitude_mode") == "fixed"
        and isinstance(need, (int, float))
        and need
        and isinstance(realized, (float, int))
    ):
        if abs(abs(realized) - abs(need)) > 1:
            warnings.append("donor-runtime-magnitude-differs-from-nominal")
    # Compare like for like, never a nominal coefficient with an observed post-stack delta.
    if offer.get("magnitude_mode") and offer["magnitude_mode"] == donor.get("magnitude_mode"):
        if (
            isinstance(have, (int, float))
            and isinstance(need, (int, float))
            and abs(need) > 0
            and abs(have) < abs(need)
        ):
            quality *= max(0.4, abs(have / need))
            warnings.append("weaker-nominal-effect")
    return quality, warnings


def guide_swaps(parents, candidates, requirements, profiles, limit):
    """Order feasible *single* substitutions, assigning each child its best supported parent.

    requirements maps a canonical parent team to the hypotheses extracted from *its* trace.
    A match identifies an ability on the proposed replacement, not a proof that it will land.
    """
    if limit <= 0:
        return []
    catalog = _catalog(profiles)
    parents = [tuple(sorted(x)) for x in parents]
    result = {}
    for child in dict.fromkeys(tuple(sorted(c)) for c in candidates):
        child_set = set(child)
        for parent in parents:
            added, removed = child_set - set(parent), set(parent) - child_set
            if len(removed) != 1 or len(added) != 1:
                continue
            donor, newcomer = next(iter(removed)), next(iter(added))
            needs = {}
            for row in requirements.get(parent, ()):
                if row["source_id"] == donor:
                    key = _token(row)
                    if key not in needs or row["weight"] > needs[key]["weight"]:
                        needs[key] = row
            if not needs:
                continue
            matches = []
            score = 0.0
            for key, req in needs.items():
                compatible = []
                for skill, effect in catalog.get(newcomer, ()):
                    if _token(effect) != key or key[-1] not in ("enemy", "ally", "self"):
                        continue
                    offer = _effect_facts(skill, effect)
                    quality, warnings = _match_quality(req, offer)
                    compatible.append((quality, offer, warnings))
                if compatible:
                    quality, offer, warnings = max(compatible, key=lambda x: x[0])
                    score += req["weight"] * (2 * quality - 1)
                    matches.append(
                        dict(
                            requirement=req,
                            skill_id=offer["skill_id"],
                            slot=offer["slot"],
                            action_id=offer["action_id"],
                            quality=quality,
                            candidate_effect=offer,
                            warnings=warnings,
                        )
                    )
                else:
                    score -= req["weight"]
            if not matches:
                continue
            candidate = dict(
                team=child, parent=parent, removed=donor, added=newcomer, score=score, matches=matches
            )
            if child not in result or result[child]["score"] < score:
                result[child] = candidate
    return sorted(result.values(), key=lambda x: -x["score"])[:limit]


def guide_composition(candidates, profiles, limit):
    """From a feasible reservoir, favor complementary damage/support and diversify tied formations."""
    if limit <= 0:
        return []
    catalog = _catalog(profiles)
    tokens = {uid: {_token(effect) for _, effect in effects} for uid, effects in catalog.items()}
    ranking = {}
    for team in dict.fromkeys(tuple(sorted(c)) for c in candidates):
        families = set()
        team_tokens = {uid: tokens.get(uid, set()) for uid in team}
        for physical in (True, False):
            attack = "DAMAGE_PHYSICAL" if physical else "DAMAGE_MAGIC"
            atk = "ATK" if physical else "MAGIC_STR"
            defense = "DEF" if physical else "MAGIC_DEF"
            for uid, unit in team_tokens.items():
                if not any(k == attack and side == "enemy" for k, _, side in unit):
                    continue
                families.add((attack, "damage"))
                other = set().union(*(fs for v, fs in team_tokens.items() if v != uid))
                if (atk, "up", "ally") in other:
                    families.add((attack, "buff"))
                if (defense, "down", "enemy") in other:
                    families.add((attack, "break"))
        all_tokens = set().union(*team_tokens.values())
        if any(k in ("ATK", "MAGIC_STR") and d == "down" and t == "enemy" for k, d, t in all_tokens):
            families.add(("protect", "weaken"))
        if any(
            t == "ally" and (k in ("HEAL", "TP") or k in ("DEF", "MAGIC_DEF") and d == "up")
            for k, d, t in all_tokens
        ):
            families.add(("protect", "party"))
        ranking[team] = len(families)
    out = []
    while ranking and len(out) < limit:

        def priority(t):
            distance = min((len(set(t) - set(other)) for other in out), default=0)
            return (ranking[t], distance) if len(out) % 2 == 0 else (distance, ranking[t])

        pick = max(ranking, key=priority)
        out.append(pick)
        del ranking[pick]
    return out
