"""Synthetic tests for exact source quotes and style regeneration."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from analytics.models import ForwardChild, Message
from analytics.providers.generation import MockGenerationProvider
from analytics.reporting.quotes import SourceQuote, select_source_quotes
from analytics.reporting.summary import SummaryComposer, SummaryConfig, build_facts
from analytics.snapshot import SnapshotBuilder

STAMP = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def snapshot_with(messages):
    builder = SnapshotBuilder(
        source_id="synthetic-source",
        account_scope="synthetic-account",
        group_id="synthetic@chatroom",
        timezone_name="Asia/Shanghai",
    )
    builder.add_messages(messages)
    return builder.build()


def message(message_id: str, text: str, *, kind: str = "text", sender: str = "u_a"):
    return Message(
        source_id="synthetic-source",
        account_scope="synthetic-account",
        group_id="synthetic@chatroom",
        message_id=message_id,
        sender_pseudonym=sender,
        sent_at=STAMP,
        kind=kind,
        text=text,
    )


class SourceQuoteTests(unittest.TestCase):
    def test_selection_is_exact_deduplicated_and_bounded(self):
        snapshot = snapshot_with([
            message("m-1", "第一句。第二句。"),
            message("m-2", "[图片]"),
            message("m-3", "只有一句话"),
            message("m-4", "第一句。第二句。", kind="image"),
        ])
        quotes = select_source_quotes(
            snapshot,
            ["m-1", "missing", "m-2", "m-1", "m-3"],
            max_quotes=5,
        )
        self.assertEqual([quote.evidence_id for quote in quotes], ["m-1", "m-3"])
        for quote in quotes:
            self.assertIsInstance(quote, SourceQuote)
            self.assertIn(quote.text, snapshot.messages[0].text if quote.evidence_id == "m-1" else snapshot.messages[2].text)

    def test_truncation_stops_at_sentence_boundary_and_stays_verbatim(self):
        snapshot = snapshot_with([message("m-1", "第一句。第二句。")])
        quote = select_source_quotes(snapshot, ["m-1"], max_chars=4)[0]
        self.assertEqual(quote.text, "第一句。")
        self.assertTrue(quote.truncated)
        self.assertIn(quote.text, snapshot.messages[0].text)

    def test_forward_child_and_placeholder_rules(self):
        child = ForwardChild(
            child_id="m-1/f0",
            sender_pseudonym="u_child",
            sent_at=STAMP + timedelta(seconds=1),
            kind="text",
            text="转发子项正文",
        )
        snapshot = snapshot_with([Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="synthetic@chatroom",
            message_id="m-1",
            sender_pseudonym="u_a",
            sent_at=STAMP,
            kind="chatrecord",
            text="Thread",
            forward_children=(child,),
        )])
        quotes = select_source_quotes(snapshot, ["m-1", "m-1/f0"], max_quotes=5)
        self.assertEqual([quote.evidence_id for quote in quotes], ["m-1/f0"])
        self.assertEqual(quotes[0].text, "转发子项正文")

    def test_bounds_and_input_validation(self):
        snapshot = snapshot_with([message("m-1", "正文")])
        self.assertEqual(select_source_quotes(snapshot, ["m-1"], max_quotes=0), ())
        with self.assertRaises(ValueError):
            select_source_quotes(snapshot, ["m-1"], max_chars=0)
        with self.assertRaises(ValueError):
            select_source_quotes(snapshot, ["m-1"], max_chars=2, min_chars=3)
        with self.assertRaises(TypeError):
            select_source_quotes(snapshot, "m-1")


class SummaryQuoteAndStyleTests(unittest.TestCase):
    def build(self):
        snapshot = snapshot_with([
            message("m-1", "第一条原始消息。"),
            message("m-2", "第二条原始消息。"),
        ])
        facts = build_facts(snapshot)
        fact_id = next(fact["id"] for fact in facts if fact["label"] == "total_messages")
        outputs = [
            {"summary": "Two messages.", "evidence_ids": ["m-1", "m-2"]},
            {
                "objective": "The group contains 2 messages.",
                "topics": [{"label": "Updates", "evidence_ids": ["m-1", "m-2"]}],
                "claims": [{
                    "text": "There are 2 messages.",
                    "evidence_ids": ["m-1", "m-2"],
                    "fact_ids": [fact_id],
                }],
            },
            {"roast": "Two messages and a lot of echo."},
        ]
        return snapshot, facts, outputs

    def test_summary_includes_exact_bounded_quotes(self):
        snapshot, _facts, outputs = self.build()
        result = SummaryComposer(
            MockGenerationProvider(outputs),
            config=SummaryConfig(quote_limit=1),
        ).compose(snapshot)
        self.assertEqual(len(result.quotes), 1)
        self.assertEqual(result.quotes[0]["evidence_id"], "m-1")
        self.assertEqual(result.quotes[0]["text"], "第一条原始消息。")
        self.assertIn(result.quotes[0]["text"], snapshot.messages[0].text)
        self.assertEqual(result.coverage["quotes_available"], 2)
        self.assertEqual(result.coverage["quotes_selected"], 1)
        self.assertEqual(result.coverage["quotes_truncated"], 1)
        self.assertIn("quotes_truncated:1", result.diagnostics)
        self.assertEqual(result.to_dict()["quotes"][0]["text"], "第一条原始消息。")

    def test_style_regeneration_uses_stored_summary_only(self):
        snapshot, _facts, outputs = self.build()
        result = SummaryComposer(MockGenerationProvider(outputs)).compose(snapshot)
        provider = MockGenerationProvider([
            {"roast": "2 messages, 0 new ideas."},
        ])
        roast, usage, model_id = SummaryComposer(provider).regenerate_roast(result)
        self.assertEqual(roast, "2 messages, 0 new ideas.")
        self.assertEqual(provider.calls, 1)
        self.assertEqual(usage.input_tokens, 1)
        self.assertEqual(model_id, "mock-v1")

    def test_empty_snapshot_has_no_quotes(self):
        snapshot = snapshot_with([])
        result = SummaryComposer(MockGenerationProvider([])).compose(snapshot)
        self.assertEqual(result.quotes, ())
        self.assertEqual(result.coverage["quotes_selected"], 0)


if __name__ == "__main__":
    unittest.main()
