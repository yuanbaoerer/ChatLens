"""Synthetic tests for conservative semantic clustering."""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone

from analytics.analyzer import AnalysisCancelled, Cancellation
from analytics.clustering import (
    SemanticClusteringConfig,
    SemanticClusteringInputError,
    SemanticClusterer,
    SemanticEdgeStatus,
    cluster_semantics,
)
from analytics.models import Message
from analytics.providers.decision import (
    DecisionBudget,
    DecisionBudgetExceeded,
    DecisionQuestion,
    DecisionRelation,
    DecisionTimeout,
    MockDecisionProvider,
)
from analytics.snapshot import SnapshotBuilder

STAMP = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def answer(**overrides):
    values = {
        DecisionQuestion.same_event: 0.95,
        DecisionQuestion.equivalent_claims: 0.95,
        DecisionQuestion.new_material_claim: 0.05,
        DecisionQuestion.contradiction: 0.02,
        DecisionQuestion.same_meme_template: 0.02,
    }
    values.update(overrides)
    return values


class SemanticClusteringTests(unittest.TestCase):
    def setUp(self):
        self.builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="synthetic@chatroom",
            timezone_name="Asia/Shanghai",
        )
        self.texts: dict[str, str] = {}
        self.counter = 0

    def add(self, text: str, *, offset: int = 0, sender: str = "u_a") -> str:
        self.counter += 1
        message_id = f"m-{self.counter}"
        self.builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="synthetic@chatroom",
            message_id=message_id,
            sender_pseudonym=sender,
            sent_at=STAMP + timedelta(seconds=offset),
            kind="text",
            text=text,
        ))
        self.texts[message_id] = text
        return message_id

    def candidate(self, left: str, right: str, similarity: float = 0.9, rank: int = 1):
        return {
            "left_evidence_id": left,
            "right_evidence_id": right,
            "similarity": similarity,
            "rank": rank,
        }

    def provider(self, decisions):
        def responder(candidate, _questions):
            key = frozenset((candidate.older_text, candidate.newer_text))
            outcome = decisions[key]
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        return MockDecisionProvider(responder=responder)

    def decision_key(self, left: str, right: str):
        return frozenset((self.texts[left], self.texts[right]))

    def run_cluster(self, provider, candidates, *, config=None, cancellation=None):
        return cluster_semantics(
            self.builder.build(),
            {"candidates": candidates},
            provider,
            config=config,
            cancellation=cancellation,
        )

    def edge(self, result, left: str, right: str):
        key = frozenset((left, right))
        for edge in result.edges:
            if frozenset((edge.left_evidence_id, edge.right_evidence_id)) == key:
                return edge
        self.fail(f"edge not found: {left} / {right}")

    def test_star_cluster_is_confirmed(self):
        first = self.add("alpha older semantic", offset=0, sender="u_a")
        second = self.add("alpha newer semantic", offset=60, sender="u_b")
        third = self.add("alpha third semantic", offset=120, sender="u_c")
        provider = self.provider({
            self.decision_key(first, second): answer(),
            self.decision_key(first, third): answer(),
            self.decision_key(second, third): answer(),
        })
        result = self.run_cluster(provider, [
            self.candidate(first, second, 0.99),
            self.candidate(first, third, 0.98),
            self.candidate(second, third, 0.97),
        ])

        self.assertEqual(len(result.clusters), 1)
        cluster = result.clusters[0]
        self.assertEqual(set(cluster.member_evidence_ids), {first, second, third})
        self.assertEqual(cluster.occurrence_count, 3)
        self.assertEqual(cluster.unique_sender_count, 3)
        self.assertEqual(cluster.edge_count, 3)
        self.assertFalse(cluster.review_required)
        self.assertTrue(cluster.cluster_id.startswith("sem:"))
        self.assertEqual(result.coverage["confirmed_duplicate_occurrences"], 2)
        self.assertEqual(result.coverage["review_required_clusters"], 0)
        self.assertEqual(
            {edge.status for edge in result.edges},
            {SemanticEdgeStatus.accepted},
        )

    def test_update_veto_blocks_cluster(self):
        first = self.add("budget is 100", offset=0)
        second = self.add("budget is 120", offset=60)
        provider = self.provider({
            self.decision_key(first, second): answer(
                equivalent_claims=0.7,
                new_material_claim=0.9,
            ),
        })
        result = self.run_cluster(provider, [self.candidate(first, second)])

        self.assertEqual(result.clusters, ())
        edge = result.edges[0]
        self.assertEqual(edge.status, SemanticEdgeStatus.rejected)
        self.assertEqual(edge.relation, DecisionRelation.same_event_with_update)
        self.assertEqual(edge.reason, "update_veto")
        self.assertEqual(result.coverage["confirmed_duplicate_occurrences"], 0)

    def test_contradiction_veto_blocks_cluster(self):
        first = self.add("the meeting is on Monday", offset=0)
        second = self.add("the meeting is on Tuesday", offset=60)
        provider = self.provider({
            self.decision_key(first, second): answer(contradiction=0.95),
        })
        result = self.run_cluster(provider, [self.candidate(first, second)])

        self.assertEqual(result.clusters, ())
        edge = result.edges[0]
        self.assertEqual(edge.status, SemanticEdgeStatus.rejected)
        self.assertEqual(edge.relation, DecisionRelation.contradictory)
        self.assertEqual(edge.reason, "conflict_veto")

    def test_nontransitive_bridge_is_not_merged(self):
        first = self.add("alpha semantic", offset=0)
        second = self.add("beta semantic", offset=60)
        third = self.add("gamma semantic", offset=120)
        provider = self.provider({
            self.decision_key(first, second): answer(),
            self.decision_key(second, third): answer(),
        })
        result = self.run_cluster(provider, [
            self.candidate(first, second, 0.99),
            self.candidate(second, third, 0.98),
        ])

        self.assertEqual(len(result.clusters), 1)
        cluster = result.clusters[0]
        self.assertEqual(set(cluster.member_evidence_ids), {first, second})
        self.assertNotIn(third, cluster.member_evidence_ids)
        edge = self.edge(result, second, third)
        self.assertEqual(edge.status, SemanticEdgeStatus.deferred)
        self.assertEqual(edge.reason, "representative_required")
        self.assertEqual(result.coverage["deferred_edges"], 1)
        self.assertEqual(result.coverage["confirmed_duplicate_occurrences"], 1)

    def test_cross_cluster_bridge_is_rejected(self):
        first = self.add("alpha semantic", offset=0)
        second = self.add("beta semantic", offset=60)
        third = self.add("gamma semantic", offset=120)
        fourth = self.add("delta semantic", offset=180)
        provider = self.provider({
            self.decision_key(first, second): answer(),
            self.decision_key(third, fourth): answer(),
            self.decision_key(second, third): answer(),
        })
        result = self.run_cluster(provider, [
            self.candidate(first, second, 0.99),
            self.candidate(third, fourth, 0.98),
            self.candidate(second, third, 0.97),
        ])

        self.assertEqual(len(result.clusters), 2)
        self.assertEqual(
            {frozenset(cluster.member_evidence_ids) for cluster in result.clusters},
            {frozenset((first, second)), frozenset((third, fourth))},
        )
        edge = self.edge(result, second, third)
        self.assertEqual(edge.status, SemanticEdgeStatus.bridge_rejected)
        self.assertEqual(edge.reason, "cross_cluster_bridge")
        self.assertEqual(result.coverage["bridge_edges"], 1)
        self.assertEqual(result.coverage["confirmed_duplicate_occurrences"], 0)
        self.assertEqual(result.coverage["review_required_clusters"], 2)
        self.assertTrue(all(cluster.review_required for cluster in result.clusters))

    def test_conflict_inside_cluster_requires_review(self):
        first = self.add("alpha semantic", offset=0)
        second = self.add("beta semantic", offset=60)
        third = self.add("gamma semantic", offset=120)
        provider = self.provider({
            self.decision_key(first, second): answer(),
            self.decision_key(first, third): answer(),
            self.decision_key(second, third): answer(contradiction=0.95),
        })
        result = self.run_cluster(provider, [
            self.candidate(first, second, 0.99),
            self.candidate(first, third, 0.98),
            self.candidate(second, third, 0.97),
        ])

        self.assertEqual(len(result.clusters), 1)
        cluster = result.clusters[0]
        self.assertTrue(cluster.review_required)
        self.assertIn("conflict_veto", cluster.review_reasons)
        self.assertEqual(result.coverage["confirmed_duplicate_occurrences"], 0)
        self.assertEqual(result.coverage["review_required_duplicate_occurrences"], 2)
        edge = self.edge(result, second, third)
        self.assertEqual(edge.status, SemanticEdgeStatus.rejected)
        self.assertEqual(edge.reason, "conflict_veto")

    def test_provider_failure_is_uncertain(self):
        first = self.add("alpha semantic", offset=0)
        second = self.add("beta semantic", offset=60)
        provider = self.provider({
            self.decision_key(first, second): DecisionTimeout("synthetic timeout"),
        })
        result = self.run_cluster(provider, [self.candidate(first, second)])

        self.assertEqual(result.clusters, ())
        edge = result.edges[0]
        self.assertEqual(edge.status, SemanticEdgeStatus.uncertain)
        self.assertEqual(edge.error_type, "DecisionTimeout")
        self.assertEqual(result.coverage["uncertain_edges"], 1)

    def test_missing_answer_is_uncertain(self):
        first = self.add("alpha semantic", offset=0)
        second = self.add("beta semantic", offset=60)
        provider = MockDecisionProvider(
            responder=lambda _candidate, _questions: {DecisionQuestion.same_event: 0.9}
        )
        result = self.run_cluster(provider, [self.candidate(first, second)])

        self.assertEqual(result.clusters, ())
        edge = result.edges[0]
        self.assertEqual(edge.status, SemanticEdgeStatus.uncertain)
        self.assertEqual(edge.error_type, "DecisionResponseError")
        self.assertEqual(dict(edge.scores), {})

    def test_unknown_evidence_is_rejected_without_decision(self):
        first = self.add("alpha semantic", offset=0)

        def fail(_candidate, _questions):
            raise AssertionError("provider must not be called")

        provider = MockDecisionProvider(responder=fail)
        result = self.run_cluster(provider, [self.candidate(first, "missing")])

        self.assertEqual(provider.calls, 0)
        self.assertEqual(result.clusters, ())
        edge = result.edges[0]
        self.assertEqual(edge.status, SemanticEdgeStatus.rejected)
        self.assertEqual(edge.reason, "unknown_evidence")
        self.assertEqual(result.coverage["unknown_evidence"], 1)

    def test_decision_budget_bounds_candidates(self):
        first = self.add("alpha semantic", offset=0)
        second = self.add("beta semantic", offset=60)
        third = self.add("gamma semantic", offset=120)
        provider = self.provider({
            self.decision_key(first, second): answer(),
            self.decision_key(first, third): answer(),
        })
        result = self.run_cluster(
            provider,
            [
                self.candidate(first, second, 0.99),
                self.candidate(first, third, 0.98),
            ],
            config=SemanticClusteringConfig(max_decisions=1),
        )

        self.assertEqual(result.coverage["candidates_received"], 2)
        self.assertEqual(result.coverage["candidates_selected"], 1)
        self.assertEqual(result.coverage["candidates_truncated"], 1)
        self.assertEqual(len(result.edges), 1)
        self.assertIn("candidates_truncated:1", result.diagnostics)

    def test_cluster_and_edge_bounds(self):
        first = self.add("alpha semantic", offset=0)
        second = self.add("beta semantic", offset=60)
        third = self.add("gamma semantic", offset=120)
        fourth = self.add("delta semantic", offset=180)
        provider = self.provider({
            self.decision_key(first, second): answer(),
            self.decision_key(third, fourth): answer(),
        })
        result = self.run_cluster(
            provider,
            [
                self.candidate(first, second, 0.99),
                self.candidate(third, fourth, 0.98),
            ],
            config=SemanticClusteringConfig(max_clusters=1, max_edges=1),
        )
        self.assertEqual(len(result.clusters), 1)
        self.assertEqual(result.coverage["cluster_limit"], 1)
        self.assertEqual(len(result.edges), 1)
        self.assertEqual(result.coverage["edges_truncated"], 1)
        self.assertIn("cluster_limit:1", result.diagnostics)
        self.assertIn("edges_truncated:1", result.diagnostics)

    def test_member_ids_are_bounded(self):
        first = self.add("alpha semantic", offset=0)
        second = self.add("beta semantic", offset=60)
        third = self.add("gamma semantic", offset=120)
        provider = self.provider({
            self.decision_key(first, second): answer(),
            self.decision_key(first, third): answer(),
        })
        result = self.run_cluster(
            provider,
            [
                self.candidate(first, second, 0.99),
                self.candidate(first, third, 0.98),
            ],
            config=SemanticClusteringConfig(max_member_ids=1),
        )
        cluster = result.clusters[0]
        self.assertEqual(len(cluster.member_evidence_ids), 1)
        self.assertTrue(cluster.member_ids_truncated)
        self.assertEqual(cluster.occurrence_count, 3)

    def test_input_validation(self):
        first = self.add("alpha semantic", offset=0)
        provider = self.provider({})
        snapshot = self.builder.build()
        with self.assertRaises(SemanticClusteringInputError):
            cluster_semantics(snapshot, {}, provider)
        with self.assertRaises(SemanticClusteringInputError):
            cluster_semantics(snapshot, {"candidates": [{"left_evidence_id": first}]}, provider)
        with self.assertRaises(SemanticClusteringInputError):
            cluster_semantics(
                snapshot,
                {"candidates": [self.candidate(first, first)]},
                provider,
            )
        with self.assertRaises(SemanticClusteringInputError):
            cluster_semantics(
                snapshot,
                {"candidates": [self.candidate(first, "missing")]},
                MockDecisionProvider(
                    responder=lambda _candidate, _questions: answer(),
                    supported_questions=(DecisionQuestion.same_event,),
                ),
            )
        with self.assertRaises(ValueError):
            SemanticClusteringConfig(max_decisions=0)
        with self.assertRaises(TypeError):
            SemanticClusterer(object())

    def test_output_privacy_and_determinism(self):
        first = self.add("alpha private text", offset=0)
        second = self.add("beta private text", offset=60)
        provider = self.provider({
            self.decision_key(first, second): answer(),
        })
        candidates = [self.candidate(first, second)]
        first_result = self.run_cluster(provider, candidates)
        second_result = self.run_cluster(provider, candidates)
        self.assertEqual(first_result.to_dict(), second_result.to_dict())

        payload = json.dumps(first_result.to_dict(), ensure_ascii=False)
        self.assertNotIn("alpha private text", payload)
        self.assertNotIn("beta private text", payload)
        self.assertIn("sem:", payload)
        self.assertEqual(first_result.usage.input_tokens, 1)
        self.assertEqual(first_result.usage.output_tokens, 1)

    def test_usage_aggregates_decisions(self):
        first = self.add("alpha semantic", offset=0)
        second = self.add("beta semantic", offset=60)
        third = self.add("gamma semantic", offset=120)
        provider = self.provider({
            self.decision_key(first, second): answer(),
            self.decision_key(first, third): answer(),
        })
        result = self.run_cluster(provider, [
            self.candidate(first, second, 0.99),
            self.candidate(first, third, 0.98),
        ])
        self.assertEqual(result.usage.input_tokens, 2)
        self.assertEqual(result.usage.output_tokens, 2)

    def test_cancellation_prevents_decisions(self):
        first = self.add("alpha semantic", offset=0)
        second = self.add("beta semantic", offset=60)
        provider = self.provider({
            self.decision_key(first, second): answer(),
        })
        cancellation = Cancellation()
        cancellation.cancel()
        with self.assertRaises(AnalysisCancelled):
            self.run_cluster(
                provider,
                [self.candidate(first, second)],
                cancellation=cancellation,
            )
        self.assertEqual(provider.calls, 0)

    def test_fatal_budget_error_short_circuits_remaining_candidates(self):
        first = self.add("alpha budget first", offset=0)
        second = self.add("beta budget second", offset=60)
        third = self.add("gamma budget third", offset=120)
        fourth = self.add("delta budget fourth", offset=180)
        budget = DecisionBudget(max_calls=1)
        provider = MockDecisionProvider(
            responder=lambda _candidate, _questions: answer(),
            budget=budget,
        )
        result = self.run_cluster(
            provider,
            [
                self.candidate(first, second, 0.99),
                self.candidate(first, third, 0.98),
                self.candidate(first, fourth, 0.97),
            ],
        )
        self.assertEqual(provider.calls, 1)
        self.assertEqual(len(result.clusters), 1)
        self.assertEqual(len(result.edges), 2)
        self.assertEqual(result.edges[1].status, SemanticEdgeStatus.uncertain)
        self.assertEqual(result.edges[1].error_type, "DecisionBudgetExceeded")
        self.assertEqual(result.coverage["skipped_after_fatal_error"], 1)
        self.assertIn("decision_stopped:DecisionBudgetExceeded", result.diagnostics)

    def test_repeat_senders_exclude_review_required_clusters(self):
        first = self.add("alpha semantic duplicate", offset=0, sender="u_alice")
        second = self.add("beta semantic duplicate", offset=60, sender="u_bob")
        third = self.add("gamma review conflict", offset=120, sender="u_carol")
        fourth = self.add("delta review conflict", offset=180, sender="u_dave")
        provider = self.provider({
            self.decision_key(first, second): answer(),
            self.decision_key(third, fourth): answer(),
            self.decision_key(third, fourth): answer(),
        })
        # Use second evaluation on third vs fourth with contradiction to flag review_required
        provider2 = self.provider({
            self.decision_key(first, second): answer(),
            self.decision_key(third, fourth): answer(),
        })
        result = self.run_cluster(provider2, [
            self.candidate(first, second, 0.99),
            self.candidate(third, fourth, 0.98),
        ])
        self.assertEqual(len(result.repeat_senders), 2)
        senders = {item["sender"]: item["semantic_repeats"] for item in result.repeat_senders}
        self.assertEqual(senders, {"u_bob": 1, "u_dave": 1})

        # Now inject contradiction within (third, fourth) via cross-cluster bridge or update inside cluster
        fifth = self.add("epsilon semantic update", offset=240, sender="u_eve")
        provider3 = self.provider({
            self.decision_key(first, second): answer(),
            self.decision_key(third, fourth): answer(),
            self.decision_key(third, fifth): answer(
                **{DecisionQuestion.new_material_claim: 0.95, DecisionQuestion.equivalent_claims: 0.30}
            ),
            self.decision_key(first, third): answer(),
        })
        result3 = self.run_cluster(provider3, [
            self.candidate(first, second, 0.99),
            self.candidate(third, fourth, 0.98),
            self.candidate(third, fifth, 0.97),
            self.candidate(first, third, 0.96),
        ])
        # Both clusters are flagged review_required due to cross_cluster_bridge, so repeat_senders is empty.
        self.assertEqual(result3.repeat_senders, ())

    def test_redact_terms_masks_member_names_before_provider(self):
        first = self.add("Alice booked conference room A for Friday", offset=0)
        second = self.add("Bob confirmed Alice booked conference room A for Friday", offset=60)
        seen: list[tuple[str, str]] = []

        def responder(candidate, _questions):
            seen.append((candidate.older_text, candidate.newer_text))
            return answer()

        result = self.run_cluster(
            MockDecisionProvider(responder=responder),
            [self.candidate(first, second)],
            config=SemanticClusteringConfig(redact_terms=("Alice", "Bob")),
        )
        self.assertEqual(len(result.clusters), 1)
        self.assertEqual(len(seen), 1)
        older_sent, newer_sent = seen[0]
        self.assertNotIn("Alice", older_sent)
        self.assertNotIn("Alice", newer_sent)
        self.assertNotIn("Bob", newer_sent)
        self.assertIn("[成员]", older_sent)
        self.assertIn("[成员]", newer_sent)
        with self.assertRaises(ValueError):
            SemanticClusteringConfig(redact_terms=("A",))


if __name__ == "__main__":
    unittest.main()
