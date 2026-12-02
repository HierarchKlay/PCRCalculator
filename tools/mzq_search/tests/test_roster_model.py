import math
import unittest

from mzq_search.roster_model import guide_children


class RosterModelTests(unittest.TestCase):
    def test_exploit_then_explore_with_shift_invariance(self):
        good, weak = (1, 2, 3, 4, 5), (1, 2, 3, 4, 6)
        strong_child, weak_child = (1, 2, 3, 5, 7), (1, 2, 3, 6, 7)
        novel = (8, 9, 10, 11, 12)
        observed = [(good, 80), (weak, 10), (tuple(reversed(good)), 70)]
        proposals = [weak_child, novel, good, strong_child, tuple(reversed(weak_child))]
        expected = [strong_child, novel, weak_child]
        self.assertEqual(guide_children(observed, proposals, 8), expected)
        shifted = [(team, score + 400_000_000) for team, score in reversed(observed)]
        self.assertEqual(guide_children(shifted, proposals, 8), expected)

    def test_balanced_marginals_still_learn_pair_interaction(self):
        # Individual contributions cancel exactly; only pair compatibility predicts quality.
        observations = [
            ((a, b, 5, 6, 7), 100 if (a, b) in ((1, 3), (2, 4)) else 0) for a in (1, 2) for b in (3, 4)
        ]
        bad, good = (1, 4, 5, 6, 8), (1, 3, 5, 6, 8)
        self.assertEqual(guide_children(observations, [bad, good], 1), [good])

    def test_empty_history_uses_proposal_order_then_novelty(self):
        a, b, c = (1, 2, 3, 4, 5), (1, 2, 3, 4, 6), (7, 8, 9, 10, 11)
        self.assertEqual(guide_children([], [a, b, c], 2), [a, c])
        self.assertEqual(guide_children([(a, 1)], [a], 1), [])
        self.assertEqual(guide_children([], [a], 0), [])
        with self.assertRaisesRegex(ValueError, "finite"):
            guide_children([(a, math.nan)], [b], 1)
        with self.assertRaises(ValueError):
            guide_children([], [(1, 2, 3, 4)], 1)
