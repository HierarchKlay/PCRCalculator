"""Optional cold-start operators to protect regular actions interrupted by a UB."""

from collections import defaultdict
from statistics import median

from .axis_search import _active_rows, _first_fatal
from .genesis import _with_gates


def complete_actions(request, response, limit=12):
    """Try observable completion boundaries of the caster after a premature UB.

    The original action may change when a UB is delayed. Multiple independent
    timings are therefore proposed and validated by simulation. Skills qualify
    only when another execution by the same unit really completed for longer and
    delivered a buff, debuff or TP to another party member.
    """
    if limit <= 0:
        return []
    stats = response.get("Stats") or {}
    players = [p["unitId"] for p in response["PlayerList"]]
    party = set(players)
    effects = {
        (e["SourceUnitId"], e["SkillId"])
        for e in stats.get("BuffDebuffEvents") or ()
        if e.get("SourceUnitId") in party and e.get("Value") and e.get("SkillId")
    }
    effects.update(
        (e["SourceUnitId"], e["SkillId"])
        for e in stats.get("TpChangeEvents") or ()
        if e.get("SourceUnitId") in party
        and e.get("TargetUnitId") in party
        and e["SourceUnitId"] != e["TargetUnitId"]
        and e.get("AppliedDelta", 0) > 0
        and e.get("SetEnergyTypeName") == "BY_CHANGE_ENERGY"
        and e.get("SkillId")
    )
    casts = stats.get("UBTime") or []
    horizon = int(request.get("BattleTime") or 90) * 60
    if len(casts) != len(players):
        return []
    death = _first_fatal(response)
    anchor = death["Frame"] if death else response["BattleFrames"]
    rows = _active_rows(request, response)
    acts = defaultdict(list)
    for e in stats.get("SkillExecEvents") or ():
        if e["UnitId"] in party:
            acts[e["UnitId"]].append(e)
    candidates = []
    for lane, uid in enumerate(players):
        for action in acts[uid]:
            if (uid, action["SkillId"]) not in effects:
                continue
            start, end = action["StartFrame"], action["EndFrame"]
            if end > anchor:
                continue
            encoded = next((i for i, t in enumerate(casts[lane]) if int(t) == end), None)
            if encoded is None:
                continue
            durations = [
                x["EndFrame"] - x["StartFrame"]
                for x in acts[uid]
                if x["SkillId"] == action["SkillId"] and x["EndFrame"] - x["StartFrame"] > 10
            ]
            if not durations:
                continue
            duration = round(median(durations))
            played = end - start
            if played > 0.35 * duration:
                continue
            complete = sorted(
                {
                    a["EndFrame"] + 1
                    for a in acts[uid]
                    if a["StartFrame"] > end
                    and a["EndFrame"] - a["StartFrame"] > 10
                    and a["EndFrame"] <= end + 3 * duration
                }
            )
            timings = complete[:1] + [start + duration + 1] + complete[1:2]
            for order, t in enumerate(dict.fromkeys(timings)):
                if not end < t < horizon - 1:
                    continue
                candidates.append((played / duration, order, anchor - end, lane, encoded, t))
    seen = set()
    result = []
    for _, _, _, lane, idx, t in sorted(candidates):
        edit = (lane, idx, t)
        if edit in seen:
            continue
        seen.add(edit)
        q = _with_gates(request, response, players, rows, [edit], horizon)
        result.append((f"complete-regular-{lane + 1}-{idx + 1}-at-{t}", q))
        if len(result) == limit:
            break
    return result
