"""Opt-in, single-gate neighborhood from a frozen axis and one observed battle.

Run with python -m mzq_search.burst_polish --help. New trajectories are scored
by the engine. An observed support interval or wasted TP is only a proposal.
"""

import argparse
import json
import random
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
from statistics import mean

from .role_swaps import _attack_stats, _physical
from .search_sim import Simulations
from .survival import survival_metrics
from .trace_intervals import buff_end_exclusive


def _overflow_moves(events, previous, when):
    ready = None
    for e in events:
        f = e["Frame"]
        if not previous < f < when:
            continue
        if e.get("CrossedReady"):
            ready = f
        if e.get("IsReadyAfter") is False:
            ready = None
        waste = e.get("OverflowDelta", 0)
        if e.get("IsReadyBefore") and waste > 0 and ready is not None and ready + 1 < f:
            evidence = {
                "family": "tp",
                "overflow": waste,
                "overflow_frame": f,
                "ready_frame": ready,
                "source_id": e.get("SourceUnitId"),
                "skill_id": e.get("SkillId"),
            }
            for target in {ready + 1, f - 1}:
                yield waste, target, evidence


def _active_count(effects, frame):
    return sum(start < frame < end for start, end, _ in effects)


def _supports_hit(event, uid, boss, actor_kinds, boss_kinds, critical):
    kind, target = event["BuffParamKindName"], event["TargetUnitId"]
    if event["SourceUnitId"] == uid or (not critical and "CRITICAL_DAMAGE_RATE" in kind):
        return False
    return (kind in actor_kinds and target == uid and event["IsBuff"]) or (
        kind in boss_kinds and target == boss and not event["IsBuff"]
    )


def _burst_moves(uid, when, cast_skill, next_cast, boss, hits, buffs, radius, battle_end):
    # The spend event identifies the actual UB skill, including its equipped variant.
    groups = defaultdict(int)
    for hit in hits:
        if hit.get("SkillId") != cast_skill or hit.get("TargetUnitId") != boss:
            continue
        f = hit["Frame"]
        if _physical(hit) is None or hit.get("IsSlipDamage"):
            continue
        if when <= f < next_cast and f - when <= radius and hit.get("Damage", 0) > 0:
            groups[f, _physical(hit), bool(hit.get("IsCritical"))] += hit["Damage"]
    for (hit_frame, physical, critical), damage in groups.items():
        actor_kinds, boss_kinds = _attack_stats(physical)
        eligible = []
        for e in buffs:
            if not _supports_hit(e, uid, boss, actor_kinds, boss_kinds, critical):
                continue
            start, end = e.get("StartFrame"), buff_end_exclusive(e, battle_end)
            if (
                start is not None
                and end is not None
                and end - start >= 2
                and start - radius <= hit_frame <= end + radius
            ):
                eligible.append((start, end, e))

        now = _active_count(eligible, hit_frame)
        for start, end, e in eligible:
            if start < hit_frame < end:
                continue
            target_hit = start + 1 if hit_frame <= start else end - 1
            gain = _active_count(eligible, target_hit) - now
            if gain <= 0:
                continue
            shift = target_hit - hit_frame
            evidence = {
                "family": "burst",
                "source_id": e["SourceUnitId"],
                "support_action": e.get("ActionId"),
                "kind": e["BuffParamKindName"],
                "target_id": e["TargetUnitId"],
                "window": [start, e["EndFrame"]],
                "ub_skill": cast_skill,
                "hit_frame": hit_frame,
                "hit_damage": damage,
                "target_hit": target_hit,
                "active_events_before": now,
                "active_events_proposed": now + gain,
            }
            if e["EndFrame"] == -1:
                evidence["active_through_battle_frame"] = battle_end
            yield damage * gain, when + shift, evidence


def propose(request, response, limit=24, radius=180, family="both"):
    """Keep every other control unchanged. Require an unambiguous, realized frame gate."""
    if family not in {"both", "burst", "tp"} or limit < 0 or radius < 1:
        raise ValueError("invalid proposal family, move limit, or radius")
    if any(
        request.get(k)
        for k in (
            "IsAutoMode",
            "IsSetMode",
            "UseSequenceUB",
            "IsSemanMode",
            "SemanUBSequenceData",
            "EventControls",
        )
    ):
        return []
    party = [p["unitId"] for p in request["PlayerList"]]
    if [p["unitId"] for p in response["PlayerList"]] != party:
        raise ValueError("engine roster order differs from the input axis")
    stats = response["Stats"]
    rows = request.get("UBExecTimeList") or []
    boss = next((e["unitId"] for e in response.get("EnemyList", []) if e.get("unitId")), None)
    toggles = request.get("SetToggles") or [False] * len(party)
    if len(rows) < len(party) or len(toggles) != len(party):
        return []
    tp, hits = defaultdict(list), defaultdict(list)
    for e in stats.get("TpChangeEvents") or ():
        tp[e["TargetUnitId"]].append(e)
    for e in stats.get("HitTraceEvents") or ():
        hits[e["SourceUnitId"]].append(e)
    buffs = [e for e in stats.get("BuffDebuffEvents") or () if e["SourceUnitId"] in party]
    end = response["BattleFrames"]
    by_family = {"tp": {}, "burst": {}}
    for lane, (uid, manual, casts) in enumerate(zip(party, rows, stats["UBTime"])):
        if toggles[lane] or not manual:
            continue
        other = {int(t) for i, row in enumerate(rows) if i != lane for t in row}
        gates = [int(t) for t in manual]
        actual = [int(t) for t in casts]
        spent = {
            e["Frame"]: e.get("SkillId") for e in tp[uid] if e.get("SetEnergyTypeName") == "BY_USE_SKILL"
        }
        for j, when in enumerate(actual):
            if gates.count(when) != 1 or actual.count(when) != 1:
                continue
            i = gates.index(when)
            # A queued earlier command may have triggered this cast. Skip any
            # prefix where commands and responses have not matched one-to-one.
            if i != j or any(command > realized for command, realized in zip(gates[:i], actual[:j])):
                continue
            prev = actual[j - 1] if j else -1
            after = actual[j + 1] if j + 1 < len(actual) else end + 1
            low = max(0, prev + 1, gates[i - 1] + 1 if i else 0, when - radius)
            high = min(
                end - 1, after - 1, gates[i + 1] - 1 if i + 1 < len(gates) else end - 1, when + radius
            )
            suggestions = []
            if family in ("both", "tp"):
                suggestions.extend(_overflow_moves(tp[uid], prev, when))
            if family in ("both", "burst") and spent.get(when) and boss:
                suggestions.extend(
                    _burst_moves(uid, when, spent[when], after, boss, hits[uid], buffs, radius, end)
                )
            for score, target, info in suggestions:
                if not low <= target <= high or target == when or target in other:
                    continue
                group = by_family[info["family"]]
                key = lane, i, target
                if key in group and group[key][0] >= score:
                    continue
                evidence = dict(
                    info,
                    unit_id=uid,
                    lane=lane,
                    index=i,
                    old_gate=manual[i],
                    new_gate=round(target + manual[i] - when, 6),
                )
                group[key] = score, evidence
    ranked = {
        k: sorted(
            gr.values(),
            key=lambda row: (
                -row[0],
                abs(row[1]["new_gate"] - row[1]["old_gate"]),
                row[1]["unit_id"],
                row[1]["new_gate"],
            ),
        )
        for k, gr in by_family.items()
    }
    chosen, seen = [], set()
    for i in range(max((len(v) for v in ranked.values()), default=0)):
        for group in ("burst", "tp"):
            if len(chosen) >= limit or i >= len(ranked[group]):
                continue
            _, e = ranked[group][i]
            key = e["lane"], e["index"], e["new_gate"]
            if key in seen:
                continue
            seen.add(key)
            trial = deepcopy(request)
            trial["UBExecTimeList"][e["lane"]][e["index"]] = e["new_gate"]
            chosen.append((trial, e))
    return chosen


def _support_at(response, proposal, frame, physical=None, critical=None):
    """Record open-interval support coverage; expired and replaced effects can share an action ID."""
    events = (response.get("Stats") or {}).get("BuffDebuffEvents")
    if events is None:
        return {"matching_record_count": None, "proposed_action_records": None}
    party = {p["unitId"] for p in response["PlayerList"]}
    uid = proposal["unit_id"]
    boss = response["EnemyList"][0]["unitId"]
    active = []
    for event in events:
        start = event.get("StartFrame")
        end = buff_end_exclusive(event, response.get("BattleFrames"))
        if (
            event["SourceUnitId"] in party
            and start is not None
            and end is not None
            and start < frame < end
        ):
            active.append(event)
    actor_kinds, boss_kinds = _attack_stats(physical)
    count = None
    if physical is not None and critical is not None:
        count = sum(_supports_hit(e, uid, boss, actor_kinds, boss_kinds, critical) for e in active)
    exact = (
        [
            {"start": e["StartFrame"], "end": e["EndFrame"], "value": e.get("Value")}
            for e in active
            if e["SourceUnitId"] == proposal["source_id"]
            and e.get("ActionId") == proposal["support_action"]
            and e["TargetUnitId"] == proposal["target_id"]
            and e["BuffParamKindName"] == proposal["kind"]
            and e["IsBuff"] == (proposal["target_id"] == uid)
        ]
        if proposal.get("support_action") is not None
        else None
    )
    return {"matching_record_count": count, "proposed_action_records": exact}


def _cast_audit(response, proposal, boss):
    """Associate positive direct boss hits to the paid skill between two consecutive UBs of this actor."""
    uid, index = proposal["unit_id"], proposal["index"]
    stats = response.get("Stats") or {}
    lanes = [i for i, p in enumerate(response.get("PlayerList") or ()) if p.get("unitId") == uid]
    rows = stats.get("UBTime") or []
    if len(lanes) != 1 or lanes[0] >= len(rows) or index >= len(rows[lanes[0]]):
        return {"status": "cast-missing"}
    casts = rows[lanes[0]]
    cast = int(casts[index])
    result = {"cast": casts[index], "actor_casts": casts}
    if sum(int(t) == cast for t in casts) != 1:
        return {**result, "status": "cast-ambiguous-within-frame"}
    enemies = response.get("EnemyList") or []
    if not boss or not enemies or enemies[0].get("unitId") != boss:
        return {**result, "status": "main-target-missing-or-different"}
    spent = {
        e.get("SkillId")
        for e in stats.get("TpChangeEvents") or ()
        if e["TargetUnitId"] == uid
        and e["Frame"] == cast
        and e.get("SetEnergyTypeName") == "BY_USE_SKILL"
    }
    if spent != {proposal["ub_skill"]}:
        return {**result, "status": "cast-skill-unverified"}
    if stats.get("HitTraceEvents") is None:
        return {**result, "status": "hit-trace-missing"}
    until = int(casts[index + 1]) if index + 1 < len(casts) else response["BattleFrames"] + 1
    packets = {}
    for hit in stats["HitTraceEvents"]:
        f = hit["Frame"]
        if not (
            cast <= f < until
            and hit["SourceUnitId"] == uid
            and hit["TargetUnitId"] == boss
            and hit.get("SkillId") == proposal["ub_skill"]
            and hit.get("Damage", 0) > 0
            and not hit.get("IsSlipDamage")
        ):
            continue
        key = f, hit.get("DamageTypeName"), hit.get("IsCritical")
        if key not in packets:
            packets[key] = {
                "frame": f,
                "damage_type": key[1],
                "critical": key[2],
                "hits": 0,
                "damage": 0,
                **_support_at(response, proposal, f, _physical(hit), key[2]),
            }
        packets[key]["hits"] += 1
        packets[key]["damage"] += hit["Damage"]
    groups = sorted(packets.values(), key=lambda g: g["frame"])
    return {
        **result,
        "status": "observed" if groups else "no-positive-direct-boss-hits",
        "packets": groups,
        "damage": sum(g["damage"] for g in groups),
        "hits": sum(g["hits"] for g in groups),
        "critical_hits": sum(g["hits"] for g in groups if g["critical"] is True),
        "critical_unknown_hits": sum(g["hits"] for g in groups if g["critical"] is None),
    }


def burst_hit_audit(original, selected, proposal):
    if proposal.get("family") != "burst":
        return None
    enemies = original.get("EnemyList") or []
    boss = enemies[0].get("unitId") if enemies else None
    before, after = (_cast_audit(r, proposal, boss) for r in (original, selected))
    # Proposal generation groups by hit frame, damage type and critical flag. Retain all
    # possible matches if unlike packets produce the same damage at that frame.
    projections = []
    for group in before.get("packets", ()):
        if group["frame"] == proposal["hit_frame"] and group["damage"] == proposal["hit_damage"]:
            projections.append(
                {
                    "damage_type": group["damage_type"],
                    "critical": group["critical"],
                    **_support_at(
                        original,
                        proposal,
                        proposal["target_hit"],
                        _physical({"DamageTypeName": group["damage_type"]}),
                        group["critical"],
                    ),
                }
            )
    return {
        "unit_id": proposal["unit_id"],
        "ub_index": proposal["index"],
        "ub_skill": proposal["ub_skill"],
        "boss_id": boss,
        "support_source_id": proposal["source_id"],
        "support_action_id": proposal["support_action"],
        "support_target_id": proposal["target_id"],
        "support_kind": proposal["kind"],
        "projected_hit_frame": proposal["target_hit"],
        "baseline_trace_at_projected_frame": projections,
        "baseline": before,
        "selected": after,
        "direct_boss_damage_delta": after["damage"] - before["damage"]
        if "damage" in before and "damage" in after
        else None,
    }


def run(
    request,
    sims,
    *,
    moves=24,
    screen=3,
    holdout=32,
    seed=20261203,
    radius=180,
    family="both",
    freeze=None,
):
    if min(moves, screen, holdout, radius) < 1 or family not in {"tp", "burst", "both"}:
        raise ValueError("positive moves, screen, holdout, radius and a supported family are required")
    seeds = random.Random(seed).sample(range(1, 2**31), 1 + screen + holdout)
    discovery, validation = seeds[1 : 1 + screen], seeds[1 + screen :]
    trace = sims.many([(request, seeds[0])], detailed=True)[0]
    choices = [(request, {"family": "unchanged"}), *propose(request, trace, moves, radius, family)]
    observations = sims.many([(r, s) for r, _ in choices for s in discovery])
    scores = [
        mean(row["OnceResult"]["currentDamage"] for row in observations[i : i + screen])
        for i in range(0, len(observations), screen)
    ]
    best = max(range(len(scores)), key=scores.__getitem__)
    winner, explanation = choices[best]
    if freeze:
        freeze(winner)
    selected_trace = sims.many([(winner, seeds[0])], detailed=True)[0] if best else trace
    diagnostics = []
    for current_request, result in ((request, trace), (winner, selected_trace)):
        fact = survival_metrics(current_request, result)
        actor = explanation.get("unit_id")
        fact["actor_tp_overflow"] = (
            sum(
                e.get("OverflowDelta", 0)
                for e in result["Stats"].get("TpChangeEvents") or ()
                if e.get("TargetUnitId") == actor
            )
            if actor is not None
            else None
        )
        if actor is not None:
            casts = result["Stats"]["UBTime"][explanation["lane"]]
            index = explanation["index"]
            fact["actor_cast_at_original_index"] = casts[index] if index < len(casts) else None
        diagnostics.append(fact)
    trials = sims.many([(r, s) for s in validation for r in (request, winner)])
    pairs = []
    for s, a, b in zip(validation, trials[::2], trials[1::2]):
        pairs.append(
            {
                "seed": s,
                "baseline": a["OnceResult"]["currentDamage"],
                "selected": b["OnceResult"]["currentDamage"],
                "frames": [a["BattleFrames"], b["BattleFrames"]],
                "ub_counts": [sum(map(len, a["Stats"]["UBTime"])), sum(map(len, b["Stats"]["UBTime"]))],
            }
        )
    return {
        "trace_seed": seeds[0],
        "trace_diagnostics": diagnostics,
        "burst_hit_audit": burst_hit_audit(trace, selected_trace, explanation),
        "screen_seeds": discovery,
        "selected": explanation,
        "budget_used": sims.used,
        "screening": [{"proposal": e, "mean_damage": v} for (_, e), v in zip(choices, scores)],
        "holdout_baseline": mean(p["baseline"] for p in pairs),
        "holdout_selected": mean(p["selected"] for p in pairs),
        "holdout_delta": mean(p["selected"] - p["baseline"] for p in pairs),
        "paired": pairs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "baseline", type=Path, help="JSON file containing one frozen manual battle request"
    )
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--out", type=Path, required=True, help="new or empty output directory")
    parser.add_argument("--family", choices=("both", "tp", "burst"), default="both")
    parser.add_argument(
        "--seed",
        type=int,
        default=20261203,
        help="random seed for disjoint trace, screen and holdout panels",
    )
    for arg, default, usage in (
        ("batch-size", 2, "maximum battles submitted per engine request"),
        ("moves", 24, "maximum number of one-gate candidates"),
        ("screen", 3, "common scoring seeds per candidate"),
        ("holdout", 32, "fresh paired validation seeds"),
        ("radius", 180, "maximum frame displacement from the original gate"),
    ):
        parser.add_argument("--" + arg, type=int, default=default, help=usage)
    a = parser.parse_args()
    if min(a.batch_size, a.moves, a.screen, a.holdout, a.radius) < 1:
        parser.error("batch-size, moves, screen, holdout and radius must be positive")
    if a.out.exists() and (not a.out.is_dir() or any(a.out.iterdir())):
        parser.error("--out requires a new or empty directory")
    request = json.loads(a.baseline.read_text(encoding="utf-8-sig"))
    if isinstance(request, list):
        if len(request) != 1:
            parser.error("supply one battle request")
        request = request[0]
    a.out.mkdir(parents=True, exist_ok=True)

    def save(name, data):
        (a.out / name).write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    maximum = 2 + (1 + a.moves) * a.screen + 2 * a.holdout
    report = run(
        request,
        Simulations(a.endpoint, maximum, batch_size=a.batch_size),
        moves=a.moves,
        screen=a.screen,
        holdout=a.holdout,
        seed=a.seed,
        family=a.family,
        radius=a.radius,
        freeze=lambda winner: save("frozen.json", [winner]),
    )
    save("report.json", report)
    print(
        json.dumps(
            {k: report[k] for k in ("selected", "holdout_delta", "budget_used")}, ensure_ascii=False
        )
    )


if __name__ == "__main__":
    main()
