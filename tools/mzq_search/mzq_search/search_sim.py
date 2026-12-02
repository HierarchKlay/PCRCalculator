"""Budgeted, fixed-seed MZQ simulation for roster and timeline search."""

from collections import OrderedDict
from hashlib import sha256
import json
import math
from urllib.parse import urlsplit

from .evaluate import _run_batch, _sample, _trial
from .operators import Candidate


def _all_lanes_equivalent(request):
    """The engine may sort an unpositioned party before its first SET/AUTO battle."""
    if any(
        request.get(field)
        for field in ("IsSemanMode", "UseSequenceUB", "SemanUBSequenceData", "EventControls")
    ):
        return False
    if any(any(request.get(field) or []) for field in ("UBExecTimeList", "SemanUBExecTimeList")):
        return False
    toggles = request.get("SetToggles")
    if toggles is not None:
        if len(toggles) != len(request["PlayerList"]) or any(type(v) is not bool for v in toggles):
            return False
        if not all(v == toggles[0] for v in toggles):
            return False
    return bool(request.get("IsAutoMode") or request.get("IsSetMode") or (toggles and all(toggles)))


def _validate(response, candidate, seed):
    if isinstance(response, dict) and response.get("Success") is True:
        players = response.get("PlayerList")
        if not isinstance(players, list) or any(not isinstance(p, dict) for p in players):
            raise RuntimeError("MZQ omitted the player order required to identify UB lanes")
        actual = [p.get("unitId") for p in players]
        expected = [p["unitId"] for p in candidate.request["PlayerList"]]
        if (
            actual != expected
            and all(type(i) is int for i in actual)
            and sorted(actual) == sorted(expected)
            and _all_lanes_equivalent(candidate.request)
        ):
            # _trial now validates the UBTime rows against the engine's actual roster.
            candidate = Candidate(candidate.id, dict(candidate.request, PlayerList=players))
    _trial(response, candidate, seed)


def _compact(result):
    # Only these stats are consumed when screening; diagnostic event lists can exceed 1 MB.
    stats = result["Stats"]
    return {
        **result,
        "Stats": {
            key: stats[key]
            for key in ("TotalDamage", "PlayerDamageList", "PlayerNonUbDamageList", "UBTime")
            if key in stats
        },
    }


class Simulations:
    """Count submitted battles, including a failed batch whose server-side state is unknown."""

    def __init__(self, endpoint, budget, batch_size=8, timeout=180):
        url = urlsplit(endpoint)
        if url.scheme not in ("http", "https") or not url.hostname or url.query or url.fragment:
            raise ValueError("supply an HTTP(S) MZQ base URL or /simulate endpoint")
        if type(budget) is not int or budget < 0:
            raise ValueError("budget must be a nonnegative integer")
        if type(batch_size) is not int or batch_size < 1 or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("batch_size and timeout must be positive")
        self.endpoint = endpoint.rstrip("/")
        if not self.endpoint.endswith("/simulate"):
            self.endpoint += "/simulate"
        self.budget = budget
        self.batch_size = batch_size
        self.timeout = timeout
        self.used = 0
        self._compact_cache = {}
        self._trace_cache = OrderedDict()

    def many(self, pairs, detailed=False):
        """Evaluate (request, seed) pairs in input order; only new observations cost budget.

        Compact results retain the full engine-ordered PlayerList, UB times and damage.
        The most recent four full traces are reusable across calls. Callers can mutate
        returned results without changing the cache or the supplied request.
        """
        keys = []
        missing = {}
        ready = {}
        for request, seed in pairs:
            if type(seed) is not int or not -(2**31) <= seed < 2**31:
                raise ValueError("seed must be a signed 32-bit integer")
            players = request.get("PlayerList") if isinstance(request, dict) else None
            if not players or any(
                not isinstance(p, dict) or type(p.get("unitId")) is not int for p in players
            ):
                raise ValueError("battle request requires PlayerList with integer unit IDs")
            sample = _sample(Candidate("search", request), seed)
            # _sample normalizes user-supplied evaluation flags; CalcStats is a cache tier.
            encoded = json.dumps(sample, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
            key = sha256(encoded).digest()
            keys.append(key)
            if key in ready or key in missing:
                continue
            if detailed and key in self._trace_cache:
                ready[key] = self._trace_cache[key]
                self._trace_cache.move_to_end(key)
            elif not detailed and key in self._compact_cache:
                ready[key] = self._compact_cache[key]
            else:
                sample["CalcStats"] = 383 if detailed else 3
                missing[key] = (sample, seed)

        if self.used + len(missing) > self.budget:
            raise ValueError(
                f"need {len(missing)} new simulations, remaining budget is {self.budget - self.used}"
            )
        jobs = list(missing.items())
        for i in range(0, len(jobs), self.batch_size):
            batch = jobs[i : i + self.batch_size]
            self.used += len(batch)
            results = _run_batch(self.endpoint, [sample for _, (sample, _) in batch], self.timeout)
            for (key, (sample, seed)), result in zip(batch, results):
                _validate(result, Candidate(key.hex()[:12], sample), seed)
                compact = json.dumps(_compact(result), separators=(",", ":")).encode()
                self._compact_cache[key] = compact
                if detailed:
                    trace = json.dumps(result, separators=(",", ":")).encode()
                    self._trace_cache[key] = trace
                    if len(self._trace_cache) > 4:
                        self._trace_cache.popitem(last=False)
                    ready[key] = trace
                else:
                    ready[key] = compact
        return [json.loads(ready[key]) for key in keys]
