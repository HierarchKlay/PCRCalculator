"""Controller edits and a replay-equivalence check for refining generated axes."""

from copy import deepcopy

from .axis_search import _clear_controls


def toggle_one(request, response):
    """One actor can spend TP on readiness while the other four keep their existing input."""
    if any(request.get(k) for k in ("IsSetMode", "IsSemanMode", "UseSequenceUB", "EventControls")):
        return []
    toggles = list(request.get("SetToggles") or [False] * 5)
    if len(toggles) != 5:
        return []
    rows = request.get("UBExecTimeList") or []
    result = []
    for lane, player in enumerate(response.get("PlayerList") or []):
        if toggles[lane] or lane >= len(rows) or not rows[lane]:
            continue
        q = deepcopy(request)
        q["SetToggles"] = list(toggles)
        q["SetToggles"][lane] = True
        q["UBExecTimeList"][lane] = []
        result.append((f"ready-ub-{player['unitId']}", q))
    return result


def freeze_observed(request, result):
    """For a complete rollout, translate a reactive controller into its actual decision frames."""
    if (
        result.get("BattleFrames", -1) < int(request.get("BattleTime") or 90) * 60 - 1
        and result.get("Result") != 0
    ):
        return None
    actual = (result.get("Stats") or {}).get("UBTime")
    if not isinstance(actual, list) or len(actual) != 5:
        return None
    original = request.get("UBExecTimeList") or []
    enemy_row = deepcopy(original[5]) if len(original) > 5 else []
    units = {p["unitId"]: p for p in request["PlayerList"]}
    q = deepcopy(request)
    _clear_controls(q)
    q["PlayerList"] = [deepcopy(units[p["unitId"]]) for p in result["PlayerList"]]
    q["UBExecTimeList"] = deepcopy(actual) + [enemy_row]
    return q


def equivalent(first, second):
    return (
        first["BattleFrames"] == second["BattleFrames"]
        and first["Result"] == second["Result"]
        and first["OnceResult"]["currentDamage"] == second["OnceResult"]["currentDamage"]
        and first["Stats"]["UBTime"] == second["Stats"]["UBTime"]
    )
