"""Synthetic tests for deterministic decision policy composition."""
from __future__ import annotations

import unittest

from analytics.providers.decision import (
    DecisionPolicy,
    DecisionQuestion,
    DecisionRelation,
)

REQUIRED = (
    DecisionQuestion.same_event,
    DecisionQuestion.equivalent_claims,
    DecisionQuestion.new_material_claim,
    DecisionQuestion.contradiction,
)


def answers(
    *,
    same_event: float = 0.95,
    equivalent: float = 0.95,
    new_claim: float = 0.05,
    contradiction: float = 0.02,
    meme: float | None = None,
) -> dict:
    values = {
        DecisionQuestion.same_event: same_event,
        DecisionQuestion.equivalent_claims: equivalent,
        DecisionQuestion.new_material_claim: new_claim,
        DecisionQuestion.contradiction: contradiction,
    }
    if meme is not None:
        values[DecisionQuestion.same_meme_template] = meme
    return values


class DecisionPolicyTests(unittest.TestCase):
    def test_semantic_duplicate_requires_high_equivalence_and_no_update(self):
        policy = DecisionPolicy()
        self.assertEqual(
            policy.compose(answers(), REQUIRED),
            DecisionRelation.semantic_duplicate,
        )
        self.assertEqual(
            policy.compose(answers(new_claim=0.9), REQUIRED),
            DecisionRelation.same_event_with_update,
        )

    def test_contradiction_vetoes_duplicate(self):
        policy = DecisionPolicy()
        self.assertEqual(
            policy.compose(answers(contradiction=0.95), REQUIRED),
            DecisionRelation.contradictory,
        )
        self.assertEqual(
            policy.compose(answers(contradiction=0.55), REQUIRED),
            DecisionRelation.semantic_duplicate,
        )

    def test_update_requires_same_event(self):
        policy = DecisionPolicy()
        self.assertEqual(
            policy.compose(answers(same_event=0.2, new_claim=0.9), REQUIRED),
            DecisionRelation.uncertain,
        )

    def test_middle_values_are_uncertain(self):
        policy = DecisionPolicy()
        self.assertEqual(
            policy.compose(answers(equivalent=0.75), REQUIRED),
            DecisionRelation.uncertain,
        )

    def test_low_values_are_unrelated(self):
        policy = DecisionPolicy()
        self.assertEqual(
            policy.compose(
                answers(
                    same_event=0.1,
                    equivalent=0.1,
                    new_claim=0.1,
                    contradiction=0.1,
                ),
                REQUIRED,
            ),
            DecisionRelation.unrelated,
        )

    def test_missing_required_answer_is_uncertain(self):
        policy = DecisionPolicy()
        incomplete = answers()
        del incomplete[DecisionQuestion.contradiction]
        self.assertEqual(
            policy.compose(incomplete, REQUIRED),
            DecisionRelation.uncertain,
        )
        self.assertEqual(
            policy.compose(answers(), (DecisionQuestion.same_event,)),
            DecisionRelation.uncertain,
        )

    def test_meme_template_is_a_separate_relation(self):
        policy = DecisionPolicy()
        questions = REQUIRED + (DecisionQuestion.same_meme_template,)
        self.assertEqual(
            policy.compose(answers(meme=0.95), questions),
            DecisionRelation.same_meme_template,
        )

    def test_threshold_validation(self):
        with self.assertRaises(ValueError):
            DecisionPolicy(unrelated_threshold=0.8, uncertain_lower=0.6)
        with self.assertRaises(ValueError):
            DecisionPolicy(uncertain_lower=0.95, duplicate_threshold=0.9)
        with self.assertRaises(ValueError):
            DecisionPolicy(duplicate_threshold=1.5)


if __name__ == "__main__":
    unittest.main()
