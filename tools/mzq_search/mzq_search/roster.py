"""Candidate generation for a five-unit account pool; simulation stays in the caller."""

import copy
import itertools
import math
import random
from collections import Counter, deque


def _team(ids):
    ids = tuple(ids)
    if any(type(i) is not int or i <= 0 for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("unit IDs must be distinct positive integers")
    return tuple(sorted(ids))


def _unrank(pool, size, rank):
    """Lexicographic combination at a given rank, without materializing the space."""
    chosen = []
    start = 0
    for left in range(size, 0, -1):
        for index in range(start, len(pool)):
            block = math.comb(len(pool) - index - 1, left - 1)
            if rank < block:
                chosen.append(pool[index])
                start = index + 1
                break
            rank -= block
    return chosen


def _shuffled_ranks(count, rng):
    """Sparse Fisher-Yates draws without replacement, proportional to draws made."""
    swaps = {}
    for remaining in range(count - 1, -1, -1):
        pos = rng.randrange(remaining + 1)
        rank = swaps.get(pos, pos)
        tail = swaps.pop(remaining, remaining)
        if pos != remaining:
            swaps[pos] = tail
        yield rank


class RosterSpace:
    """Sets of five unitIds. A canonical tuple denotes membership, never battle slots."""

    def __init__(self, pool, reference=(), locked=(), excluded=(), max_swaps=None, seed=0):
        self.units = {}
        for unit in pool:
            uid = unit.get("unitId")
            if type(uid) is not int or uid <= 0 or uid in self.units:
                raise ValueError("pool requires one character template per distinct positive unitId")
            self.units[uid] = copy.deepcopy(unit)
        self.reference = _team(reference)
        self.locked = frozenset(_team(locked))
        excluded = frozenset(_team(excluded))
        if self.reference and len(self.reference) != 5:
            raise ValueError("reference must contain exactly five unit IDs")
        if not (self.locked | excluded | set(self.reference)) <= self.units.keys():
            raise ValueError("unknown reference, locked or excluded unitId")
        if len(self.locked) > 5 or self.locked & excluded:
            raise ValueError("locked/excluded constraints conflict")
        if max_swaps is not None and (
            not self.reference or type(max_swaps) is not int or not 0 <= max_swaps <= 5
        ):
            raise ValueError("max_swaps requires a reference and an integer radius between 0 and 5")
        self.max_swaps = 5 if max_swaps is None else max_swaps
        self.eligible = frozenset(self.units.keys() - excluded)
        self.seed = seed
        free = self.eligible - self.locked
        self._inside = tuple(sorted(free.intersection(self.reference)))
        self._outside = tuple(sorted(free.difference(self.reference)))
        need = 5 - len(self.locked)
        self._strata = []
        for n_in in range(need + 1):
            n_out = need - n_in
            if n_out + len(self.locked.difference(self.reference)) > self.max_swaps:
                continue
            count_out = math.comb(len(self._outside), n_out)
            count = math.comb(len(self._inside), n_in) * count_out
            if count:
                self._strata.append((count, n_in, n_out, count_out))
        self.count = sum(row[0] for row in self._strata)
        if not self.count:
            raise ValueError("no feasible five-unit roster under these constraints")

    def _feasible(self, roster):
        ids = frozenset(roster)
        return (
            len(roster) == len(ids) == 5
            and self.locked <= ids <= self.eligible
            and len(ids.difference(self.reference)) <= self.max_swaps
        )

    def _from_rank(self, rank):
        for count, n_in, n_out, count_out in self._strata:
            if rank < count:
                a, b = divmod(rank, count_out)
                members = list(self.locked) + _unrank(self._inside, n_in, a)
                members.extend(_unrank(self._outside, n_out, b))
                return tuple(sorted(members))
            rank -= count
        raise IndexError("roster rank out of range")

    def _broad(self):
        used = Counter()
        if self._feasible(self.reference):
            used.update(self.reference)
            yield self.reference
        ranks = _shuffled_ranks(self.count, random.Random(self.seed))
        window = []
        while True:
            while len(window) < 8:
                rank = next(ranks, None)
                if rank is None:
                    break
                roster = self._from_rank(rank)
                if roster != self.reference:
                    window.append(roster)
            if not window:
                return
            index = min(range(len(window)), key=lambda i: sum(used[u] for u in window[i]))
            chosen = window.pop(index)
            used.update(chosen)
            yield chosen

    def _cohort(self, group, target):
        """Sample exactly target group members, honoring all original constraints."""
        group = set(group)
        buckets = [
            tuple(u for u in pool if (u in group) == inside_group)
            for inside_group in (True, False)
            for pool in (self._inside, self._outside)
        ]
        n_group = target - len(self.locked & group)
        n_other = 5 - target - len(self.locked - group)
        strata = []
        for i in range(n_group + 1):
            for j in range(n_other + 1):
                counts = (i, n_group - i, j, n_other - j)
                if counts[1] + counts[3] + len(self.locked.difference(self.reference)) > self.max_swaps:
                    continue
                sizes = [math.comb(len(pool), k) for pool, k in zip(buckets, counts)]
                size = math.prod(sizes)
                if size:
                    strata.append((size, counts, sizes))
        rng = random.Random(f"{self.seed}/cohort/{sorted(group)}/{target}")
        for rank in _shuffled_ranks(sum(row[0] for row in strata), rng):
            for size, counts, sizes in strata:
                if rank < size:
                    team = list(self.locked)
                    for pool, k, radix in zip(buckets, counts, sizes):
                        rank, choice = divmod(rank, radix)
                        team.extend(_unrank(pool, k, choice))
                    yield tuple(sorted(team))
                    break
                rank -= size

    def initial(self, limit, cohorts=()):
        """Interleave unrestricted diversity with optional same-cohort and 4+1 seeds."""
        if limit < 0:
            raise ValueError("limit must be nonnegative")
        groups = list(dict.fromkeys(_team(g) for g in cohorts))
        if any(not g or not set(g) <= self.units.keys() for g in groups):
            raise ValueError("cohorts must contain known unit IDs")
        limit = min(limit, self.count)
        broad = self._broad()
        if not groups or not limit:
            return list(itertools.islice(broad, limit))
        streams = deque(self._cohort(g, target) for target in (5, 4) for g in groups)
        result = []
        seen = set()
        # A feasible reference is always first; at least half of all further starts
        # come from the full space even when a very large cohort file is supplied.
        if self._feasible(self.reference):
            result.append(next(broad))
            seen.add(result[0])
        remaining = limit - len(result)
        for slot in range(remaining):
            choice = None
            while slot % 2 == 1 and streams and choice is None:
                stream = streams.popleft()
                choice = next((r for r in stream if r not in seen), None)
                if choice is not None:
                    streams.append(stream)
            if choice is None:
                choice = next(r for r in broad if r not in seen)
            result.append(choice)
            seen.add(choice)
        return result

    def expand(self, parents, limit, seen=()):
        """Round-robin unique, feasible one-for-one substitutions at scored parents."""
        if limit < 0:
            raise ValueError("limit must be nonnegative")
        parents = list(dict.fromkeys(_team(p) for p in parents))
        visited = {_team(p) for p in seen}.union(parents)
        streams = deque()
        for team in parents:
            if not self._feasible(team):
                raise ValueError("infeasible parent roster")
            old = sorted(set(team) - self.locked)
            new = sorted(self.eligible.difference(team))
            # Shuffle the linear indices, not full copies of five-character requests.
            swaps = list(itertools.product(old, new))
            random.Random(f"{self.seed}/{team}").shuffle(swaps)
            streams.append((set(team), iter(swaps)))
        result = []
        while streams and len(result) < limit:
            members, swaps = streams.popleft()
            for old, new in swaps:
                child = tuple(sorted(members.difference((old,)).union((new,))))
                if child not in visited and self._feasible(child):
                    result.append(child)
                    visited.add(child)
                    streams.append((members, swaps))
                    break
        return result

    @staticmethod
    def diverse_best(scored, limit):
        """Retain the best score, then alternate max-min separation and score.

        scored yields (five unit IDs, numeric objective); larger is better.
        """
        if limit < 0:
            raise ValueError("limit must be nonnegative")
        values = {}
        for roster, score in scored:
            team = _team(roster)
            if len(team) != 5 or not math.isfinite(score):
                raise ValueError("each scored record requires five unit IDs and a finite score")
            values[team] = max(values.get(team, -math.inf), score)
        ordered = sorted(values, key=lambda t: (-values[t], t))
        selected = []
        available = {t: 5 for t in ordered}
        while available and len(selected) < limit:
            if len(selected) % 2 == 1:
                team = max(available, key=lambda t: available[t])
            else:
                team = next(iter(available))
            del available[team]
            selected.append(team)
            members = set(team)
            for t in available:
                available[t] = min(available[t], len(members.difference(t)))
        return selected

    def request(self, base, roster):
        """Cold start; preserve account/boss state, discard the old team's input rows."""
        roster = _team(roster)
        if not self._feasible(roster):
            raise ValueError("infeasible roster")
        req = copy.deepcopy(base)
        req.update(
            PlayerList=[copy.deepcopy(self.units[i]) for i in roster],
            IsSetMode=True,
            IsAutoMode=False,
            SetToggles=[True] * 5,
            IsSemanMode=False,
            UseSequenceUB=False,
            UBExecTimeList=[[] for _ in range(6)],
        )
        for key in ("SemanUBExecTimeList", "SemanUBSequenceData", "EventControls"):
            req.pop(key, None)
        return req
