"""Rank feasible proposals using only roster scores observed during the current search."""

from collections import Counter, defaultdict
from itertools import combinations
from math import fsum, isfinite

from .roster import _team


def _five(ids):
    roster = _team(ids)
    if len(roster) != 5:
        raise ValueError("each roster must contain five distinct unit IDs")
    return roster


def _features(roster):
    return [(uid,) for uid in roster] + list(combinations(roster, 2))


def _fit(observed):
    """Fit a ridge model to five singletons and ten pairs per team, via coordinate descent.

    The unpenalized intercept is immaterial to ordering. Pair effects shrink more
    strongly because sparse observations provide less evidence for interactions.
    """
    feature_rows = defaultdict(list)
    rosters = sorted(observed)
    for index, team in enumerate(rosters):
        for feature in _features(team):
            feature_rows[feature].append(index)
    if not rosters:
        return {}, Counter()
    first = observed[rosters[0]]
    residual = [observed[team] - first for team in rosters]
    coefficients = dict.fromkeys(sorted(feature_rows, key=lambda f: (len(f), f)), 0.0)
    for _ in range(24):
        shift = fsum(residual) / len(residual)
        residual = [r - shift for r in residual]
        for feature, previous in coefficients.items():
            rows = feature_rows[feature]
            penalty = 4.0 if len(feature) == 1 else 16.0
            change = (fsum(residual[i] for i in rows) - penalty * previous) / (len(rows) + penalty)
            coefficients[feature] += change
            for i in rows:
                residual[i] -= change
    return coefficients, Counter({feature: len(rows) for feature, rows in feature_rows.items()})


def guide_children(scored, candidates, limit):
    """Alternate predicted damage and underrepresented units/pairs in the next batch.

    scored contains (roster, best simulated discovery damage). Each team gets one
    observation regardless of how often its axis was explored. The model does not
    reuse another boss or run, and its scores never count as simulated damage.
    Input proposals must already be feasible. Seen or duplicate proposals are skipped.
    Equal merit preserves the caller's proposal order.
    """
    if type(limit) is not int or limit < 0:
        raise ValueError("limit must be a nonnegative integer")
    observed = {}
    for ids, score in scored:
        team = _five(ids)
        if not isfinite(score):
            raise ValueError("observed damage must be finite")
        observed[team] = max(score, observed.get(team, score))
    proposals = {}
    for ids in candidates:
        team = _five(ids)
        if team not in observed and team not in proposals:
            proposals[team] = _features(team)
    if not limit or not proposals:
        return []

    coefficients, frequencies = _fit(observed)
    predicted = {team: fsum(coefficients.get(f, 0.0) for f in fs) for team, fs in proposals.items()}
    chosen = []
    while proposals and len(chosen) < limit:
        if len(chosen) % 2 == 0:
            pick = max(proposals, key=predicted.__getitem__)
        else:
            # Equal total weight for the five members and the ten pairs. Update
            # counts with already-selected proposals to diversify this batch too.
            def novelty(team):
                return fsum((2 if len(f) == 1 else 1) / (1 + frequencies[f]) for f in proposals[team])

            pick = max(proposals, key=lambda team: (novelty(team), predicted[team]))
        chosen.append(pick)
        frequencies.update(proposals.pop(pick))
    return chosen
