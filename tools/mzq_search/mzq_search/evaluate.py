"""Paired, fixed-seed scoring using PCRCalculatorServer's POST /simulate."""

import json
import math
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def _sample(candidate, seed):
    # All modified fields are replaced. The candidate and its nested settings stay intact.
    sample = candidate.request.copy()
    sample.update(
        Settings={**(sample.get("Settings") or {}), "UseFixedRandomSeed": True, "RandomSeed": seed},
        RepeatCount=1,
        NeedOnceResult=True,
        OptimizationTarget=0,
        CalcStats=3,  # Core and actual UB times, including same-frame order.
    )
    return sample


def _run_batch(url, payload, timeout):
    request = Request(url, data=json.dumps(payload, allow_nan=False).encode("utf-8"),
                      headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:
            results = json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"MZQ HTTP {exc.code}: {exc.read(512).decode(errors='replace')}") from exc
    except (URLError, OSError, ValueError) as exc:
        raise RuntimeError(f"MZQ connection or response error: {exc}") from exc
    if not isinstance(results, list) or len(results) != len(payload):
        raise RuntimeError(f"MZQ must return one item per request ({len(payload)} expected)")
    return results


def _trial(result, candidate, seed):
    label = f"{candidate.id}, seed {seed}"
    if not isinstance(result, dict) or result.get("Success") is not True:
        message = result.get("Message") if isinstance(result, dict) else result
        raise RuntimeError(f"MZQ failed for {label}: {message}")
    if type(result.get("CurrentSeed")) is not int or result["CurrentSeed"] != seed:
        raise RuntimeError(f"MZQ responded with a different seed for {label}")
    if result.get("Result") in (-1, 3):
        raise RuntimeError(f"MZQ returned invalid or withdrawn battle for {label}")
    once = result.get("OnceResult")
    damage = once.get("currentDamage") if isinstance(once, dict) else None
    if type(damage) is not int or damage < 0:
        raise RuntimeError(f"MZQ returned invalid OnceResult.currentDamage for {label}")
    if "randomSeed" in once and once["randomSeed"] != seed:
        raise RuntimeError(f"MZQ returned inconsistent OnceResult.randomSeed for {label}")

    roster = candidate.request.get("PlayerList") or []
    actual_roster = result.get("PlayerList")
    if isinstance(actual_roster, list):
        if [p.get("unitId") for p in actual_roster] != [p.get("unitId") for p in roster]:
            raise RuntimeError(f"MZQ player order differs from the input operation lanes for {label}")
    stats = result.get("Stats")
    trace = stats.get("UBTime") if isinstance(stats, dict) else None
    if not isinstance(trace, list) or len(trace) != len(roster):
        raise RuntimeError(f"MZQ returned missing or misaligned Stats.UBTime for {label}")
    for lane in trace:
        if not isinstance(lane, list) or any(
            type(t) not in (float, int) or not math.isfinite(t) or t < 0 for t in lane
        ):
            raise RuntimeError(f"MZQ returned invalid actual UB frames for {label}")
    return {"candidate_id": candidate.id, "seed": seed, "damage": damage,
            "actual_ub_frames": trace, "warnings": once.get("warnings") or []}


def evaluate(candidates, seeds, endpoint, budget, batch_size=32, timeout=180):
    """Evaluate complete pairs. Ranking uses total raw damage and baseline wins ties."""
    candidates, seeds = list(candidates), list(seeds)
    ids = [c.id for c in candidates]
    if not ids or ids[0] != "baseline" or len(set(ids)) != len(ids):
        raise ValueError("candidates must start with baseline and have unique ids")
    if not seeds or any(type(s) is not int for s in seeds) or len(set(seeds)) != len(seeds):
        raise ValueError("seeds must be a nonempty list of distinct integers")
    required = len(candidates) * len(seeds)
    if type(budget) is not int or budget < required:
        raise ValueError(f"this recipe requires {required} simulations, budget is {budget}")
    if type(batch_size) is not int or batch_size < 1 or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("batch_size and timeout must be positive")
    parsed = urlsplit(endpoint)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.query or parsed.fragment:
        raise ValueError("supply an HTTP(S) MZQ base URL or /simulate endpoint")
    url = endpoint.rstrip("/")
    if not url.endswith("/simulate"):
        url += "/simulate"

    pairs = [(c, seed) for c in candidates for seed in seeds]
    trials = []
    scores = dict.fromkeys(ids, 0)
    base_damage = {}
    for offset in range(0, required, batch_size):
        batch = pairs[offset:offset + batch_size]
        results = _run_batch(url, [_sample(c, s) for c, s in batch], timeout)
        for (candidate, seed), result in zip(batch, results):
            trial = _trial(result, candidate, seed)
            damage = trial["damage"]
            if candidate.id == ids[0]:
                base_damage[seed] = damage
            trial["delta_vs_baseline"] = damage - base_damage[seed]
            trials.append(trial)
            scores[candidate.id] += damage
    ranking = sorted(ids, key=scores.get, reverse=True)
    standings = [
        {"candidate_id": cid, "mean_damage": scores[cid] / len(seeds),
         "mean_delta_vs_baseline": (scores[cid] - scores[ids[0]]) / len(seeds)}
        for cid in ranking
    ]
    return {"winner_id": ranking[0], "baseline_id": ids[0], "simulation_count": required,
            "seeds": seeds, "metric": "mean_sampled_damage", "standings": standings, "trials": trials}
