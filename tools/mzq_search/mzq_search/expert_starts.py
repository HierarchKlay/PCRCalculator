"""Optional fixed-party cold starts from externally supplied expert demonstrations."""

from copy import deepcopy
import math

from .axis_search import _clear_controls
from .survival import _front, _id, _Seed, survival_metrics, survival_starts


def validate_model(model):
    """Check the complete private model before the first battle is submitted."""
    if not isinstance(model, list) or not model:
        raise ValueError("expert model must be a nonempty JSON array of demonstrations")
    sources = set()
    for index, record in enumerate(model):
        if not isinstance(record, dict):
            raise ValueError(f"expert model record {index} must be an object")
        source, rows = record.get("source"), record.get("rows")
        if not isinstance(source, str) or not source.strip() or source in sources:
            raise ValueError(f"expert model record {index} requires a unique nonempty source")
        sources.add(source)
        if not isinstance(rows, dict) or len(rows) != 5:
            raise ValueError(f"expert model record {index} requires five distinct unit ID rows")
        for unit, frames in rows.items():
            if (
                not isinstance(unit, str)
                or not unit.isascii()
                or not unit.isdecimal()
                or unit.startswith("0")
            ):
                raise ValueError(f"expert model record {index} has an invalid unit ID")
            if not isinstance(frames, list) or any(
                type(f) not in (int, float) or not 0 <= f <= 2**31 - 1 or not math.isfinite(f)
                for f in frames
            ):
                raise ValueError(
                    f"expert model record {index}, unit {unit} requires finite nonnegative frames"
                )
            if any(a > b for a, b in zip(frames, frames[1:])):
                raise ValueError(
                    f"expert model record {index}, unit {unit} requires nondecreasing frames"
                )
        if not any(rows.values()):
            raise ValueError(f"expert model record {index} contains no UB observations")


def _nearest(model, party):
    party = {str(uid) for uid in party}
    scored = [(len(party.intersection(record["rows"])), record) for record in model]
    return [d for n, d in sorted(scored, key=lambda p: (-p[0], p[1]["source"])) if n]


def _candidates(request, reference, teachers, limit):
    """Transcript gates are paired by actor, never by the donor's lane position."""
    roster = [p["unitId"] for p in reference["PlayerList"]]
    ready = reference["Stats"]["UBTime"]
    horizon = int(request.get("BattleTime") or 90) * 60 - 1
    # Combine the nearest source for each actor, and also try up to four complete sources.
    composite = {}
    for uid in roster:
        unit = str(uid)
        for record in teachers:
            if unit in record["rows"]:
                composite[unit] = record["rows"][unit]
                break
    sources = [("composite", composite)] + [(r["source"], r["rows"]) for r in teachers[:4]]
    policies = {}
    for prefix, weight in ((1, 1), (3, 0.5), (99, 1), (3, 1), (1, 0.5), (99, 0.5)):
        for source, rows in sources:
            q = deepcopy(request)
            _clear_controls(q)
            q["SetToggles"] = [True] * 5
            for lane, uid in enumerate(roster):
                gates = []
                for j, frame in enumerate(rows.get(str(uid), [])[:prefix]):
                    if j < len(ready[lane]):
                        frame = weight * frame + (1 - weight) * ready[lane][j]
                    frame = round(frame)
                    if 0 <= frame < horizon:
                        gates.append(frame)
                if gates:
                    q["SetToggles"][lane] = False
                    # After the transferred prefix, let this actor spend on readiness.
                    q["UBExecTimeList"][lane] = gates + [min(horizon, gates[-1] + 1)] * 64
            if not all(q["SetToggles"]):
                label = f"demo-{source[:10]}-k{prefix}-mix{weight}"
                policies.setdefault(_id(q), (label, q))
            if len(policies) >= limit:
                return list(policies.values())
    return list(policies.values())


def expert_starts(request, simulator, seed, budget, model, *, limit=4, preserve_actions=False):
    """Retain the ordinary survival search and spend at most half its allowance on demonstrations."""
    teachers = _nearest(model, [p["unitId"] for p in request["PlayerList"]])
    if budget < 8 or not teachers:
        return survival_starts(
            request, simulator, seed, budget, limit=limit, preserve_actions=preserve_actions
        )
    start = simulator.used
    # optimize() supplies canonical rows and has already played the symmetric SET probe.
    reference = simulator.many([(request, seed)])[0]
    proposals = _candidates(request, reference, teachers, budget // 2 - 1)
    ordinary_budget = budget - len(proposals) - (simulator.used - start)
    ordinary, report = survival_starts(
        request, simulator, seed, ordinary_budget, limit=limit, preserve_actions=preserve_actions
    )
    entries = [
        _Seed(label, q, {k: v for k, v in row.items() if k not in ("label", "sha256")}, _id(q))
        for (label, q), row in zip(ordinary, report["selected"])
    ]
    known = {e.key for e in entries}
    left = max(0, budget - (simulator.used - start))
    proposals = [(label, q) for label, q in proposals if _id(q) not in known][:left]
    evidence = []
    for offset in range(0, len(proposals), 2):
        jobs = proposals[offset : offset + 2]
        results = simulator.many([(q, seed) for _, q in jobs], detailed=True)
        for (label, q), result in zip(jobs, results):
            metrics = survival_metrics(q, result)
            key = _id(q)
            entries.append(_Seed(label, q, metrics, key))
            evidence.append(
                dict(label=label, sha256=key, damage=metrics["damage"], no_ko=metrics["ko_free_finish"])
            )
    selected = _front(entries)[:limit]
    feasible = report["feasible_on_search_seed"] + sum(e["no_ko"] for e in evidence)
    return [(s.label, s.request) for s in selected], dict(
        report,
        budget=budget,
        ordinary_budget=ordinary_budget,
        simulations=simulator.used - start,
        candidates=report["candidates"] + len(proposals),
        feasible_on_search_seed=feasible,
        status="observed-ko-free" if feasible else "unresolved",
        training_candidates=evidence,
        selected=[{"label": s.label, "sha256": s.key, **s.metrics} for s in selected],
    )
