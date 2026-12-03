"""Propose UB inputs that may bring another observed periodic attack-field tick before timeout."""

from collections import defaultdict
from copy import deepcopy


def _tracks(starts, packets, end):
    """Calibrate from the first cast in isolation, then follow only uniquely phased ticks."""
    casts = sorted(starts)
    first = casts[0]
    isolated = sorted(f for f in packets if first <= f < (casts[1] if len(casts) > 1 else end + 1))
    if len(isolated) < 3:
        return []
    delay, period = isolated[0] - first, isolated[1] - isolated[0]
    if any(b - a != period for a, b in zip(isolated, isolated[1:])):
        return []
    # The witness must explain the whole observed stream. A missing initial tick or
    # unrelated delivery that creates a different phase can otherwise yield a false period.
    phase_starts = defaultdict(list)
    for cast in casts:
        phase_starts[(cast + delay) % period].append(cast + delay)
    if any(not phase_starts[f % period] or f < phase_starts[f % period][0] for f in packets):
        return []

    runs = []
    for cast in casts:
        first_tick = cast + delay
        phase = phase_starts[first_tick % period]
        # No spawn ID / authoritative lifetime is present. Never assign a shared phase
        # to its newest cast, even when the preceding field might already have expired.
        if phase[0] != first_tick or first_tick not in packets:
            continue
        stop = phase[1] if len(phase) > 1 else end + 1
        f = first_tick
        parts = tuple(sorted(packets[f]))
        if len(set(parts)) != len(parts):  # conflicting deliveries to the same part
            continue
        while f < stop and f in packets and tuple(sorted(packets[f])) == parts:
            f += period
        if f > first_tick:
            runs.append((cast, (f - first_tick) // period, parts, f, stop))
    # A longer unambiguous observation on the same action/target/parts supplies
    # evidence that the field can deliver this many ticks before it naturally expires.
    longest = defaultdict(int)
    for _, n, parts, _, _ in runs:
        longest[parts] = max(longest[parts], n)
    return [
        dict(cast=cast, delay=delay, period=period, observed_ticks=n,
             last_tick=next_tick - period, projected_tick=next_tick, parts=list(parts),
             witnessed_ticks=longest[parts])
        for cast, n, parts, next_tick, stop in runs
        if stop == end + 1 and next_tick > end and n >= 2 and n < longest[parts]
    ]


def _lane_proposals(request, lane, actual, tracks, end):
    """Move an isolated gate, or the shortest contiguous set of competing field gates."""
    gates = request["UBExecTimeList"][lane]
    other_inputs = {gate for i, row in enumerate(request["UBExecTimeList"]) if i != lane for gate in row}
    for track in tracks:
        cast = track["cast"]
        i = actual.index(cast)
        # A manually queued command can execute later (or be unused). The trace
        # provides no mapping from such a UB to its input. Require a realized prefix.
        if len(gates) <= i or any(int(g) != t for g, t in zip(gates[:i + 1], actual[:i + 1])):
            continue
        shift = track["projected_tick"] - end
        start = i
        while start and int(gates[start - 1]) >= actual[start] - shift:
            start -= 1
        group = range(start, i + 1)
        # Only couple gates supported by the same field trajectory evidence. An
        # unrelated or ambiguous gate blocking the desired release stays untouched.
        covered = [t for t in tracks if t["cast"] in actual[start:i + 1]
                   and t["projected_tick"] - end <= shift]
        if len(covered) != len(group) or actual[start] < shift:
            continue
        new = [round(gates[j] - shift, 6) for j in group]
        if any(g in other_inputs for g in new):
            continue
        edits = [dict(index=j, old_gate=gates[j], actual_cast=actual[j], new_gate=g)
                 for j, g in zip(group, new)]
        yield edits, covered


def propose(request, response, limit=4):
    """Return (label, manual request, evidence) trials. Predictions never count as damage."""
    validation = response.get("Validation")
    if response.get("Success") is not True or (
        isinstance(validation, dict) and validation.get("Checked") and validation.get("Ok") is not True
    ):
        return []
    if limit < 1 or any(request.get(k) for k in (
        "IsAutoMode", "IsSetMode", "UseSequenceUB", "IsSemanMode", "SemanUBSequenceData", "EventControls"
    )):
        return []
    end = int(request.get("BattleTime") or 90) * 60 - 1
    if response.get("Result") != 2 or response.get("BattleFrames") != end:
        return []
    party = [p["unitId"] for p in request["PlayerList"]]
    if party != [p["unitId"] for p in response.get("PlayerList") or []]:
        return []
    rows = request.get("UBExecTimeList") or []
    stats = response.get("Stats") or {}
    times = stats.get("UBTime") or []
    toggles = request.get("SetToggles") or [False] * len(party)
    if min(len(rows), len(times), len(toggles)) < len(party):
        return []
    enemies = {p["unitId"] for p in response.get("EnemyList") or []}
    starts, spent, packets = defaultdict(set), defaultdict(set), defaultdict(lambda: defaultdict(list))
    lost = set()
    for hit in stats.get("HitTraceEvents") or ():
        uid, target = hit.get("SourceUnitId"), hit.get("TargetUnitId")
        if target in party and hit.get("RemainingHp") is not None and hit["RemainingHp"] <= 0:
            lost.add(target)
        if (uid in party and target in enemies and hit.get("ActionTypeName") == "ATTACK_FIELD"
                and hit.get("SkillId") and hit.get("ActionId") and hit.get("Damage", 0) > 0):
            stream = packets[uid, hit["SkillId"], hit["ActionId"], target]
            stream[hit.get("Frame")].append(hit.get("TargetPartsIndex"))
    for e in stats.get("SkillExecEvents") or ():
        if e.get("UnitId") in party:
            starts[e["UnitId"], e.get("SkillId")].add(e.get("StartFrame"))
    for e in stats.get("TpChangeEvents") or ():
        if e.get("SetEnergyTypeName") == "BY_USE_SKILL":
            spent[e.get("TargetUnitId"), e.get("SkillId")].add(e.get("Frame"))

    proposals = []
    for (uid, skill, action, target), hits in packets.items():
        lane = party.index(uid)
        casts = starts[uid, skill]
        if (toggles[lane] or uid in lost or not casts or casts != spent[uid, skill]
                or any(type(frame) is not int for frame in hits)
                or any(type(part) is not int for parts in hits.values() for part in parts)):
            continue
        actual = list(map(int, times[lane]))
        if actual != sorted(set(actual)) or not casts.issubset(actual):
            continue
        tracks = _tracks(casts, hits, end)
        for edits, covered in _lane_proposals(request, lane, actual, tracks, end):
            shift = int(edits[0]["old_gate"]) - int(edits[0]["new_gate"])
            info = dict(unit_id=uid, lane=lane, skill_id=skill, action_id=action, target_id=target,
                        deadline=end, advance=shift, edits=edits, forecast=covered)
            label = f"field-deadline-{uid}-{action}-{edits[-1]['index']}-advance-{shift}"
            proposals.append((label, info))

    ranked = sorted(proposals, key=lambda p: (-len(p[1]["forecast"]), p[1]["advance"], p[0]))
    result, seen = [], set()
    for label, info in ranked:
        key = info["lane"], tuple((e["index"], e["new_gate"]) for e in info["edits"])
        if key in seen:
            continue
        seen.add(key)
        trial = deepcopy(request)
        for edit in info["edits"]:
            trial["UBExecTimeList"][info["lane"]][edit["index"]] = edit["new_gate"]
        result.append((label, trial, info))
        if len(result) == limit:
            break
    return result
