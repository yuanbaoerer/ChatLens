"""Synthetic tests for exact activity statistics."""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from analytics.analyzer import AnalysisCancelled, AnalysisContext, Cancellation, ProgressReporter
from analytics.analyzers.activity import ActivityAnalyzer
from analytics.models import (
    ForwardChild,
    LinkMeta,
    MediaRef,
    MediaStatus,
    Message,
    QuoteRef,
)
from analytics.snapshot import SnapshotBuilder

STAMP = datetime(2026, 1, 1, 16, 30, tzinfo=timezone.utc)


def _windows_timezone_config() -> dict:
    """Windows may ship without IANA tzdata; use the explicit offset there."""
    try:
        ZoneInfo("Asia/Shanghai")
    except (ZoneInfoNotFoundError, ValueError):
        return {"utc_offset_minutes": 480}
    return {}


class ActivityAnalyzerTests(unittest.TestCase):
    def setUp(self):
        self.builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="synthetic@chatroom",
            timezone_name="Asia/Shanghai",
        )

    def add(
        self,
        message_id: str,
        *,
        text: str = "synthetic text",
        kind: str = "text",
        sender: str = "u_a",
        offset: int = 0,
        media: bool = False,
        link: bool = False,
        reply: QuoteRef | None = None,
        children: tuple[ForwardChild, ...] = (),
    ) -> None:
        self.builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="synthetic@chatroom",
            message_id=message_id,
            sender_pseudonym=sender,
            sent_at=STAMP + timedelta(seconds=offset),
            kind=kind,
            text=text,
            media_refs=(
                (MediaRef(media_id="media-1", kind="image", status=MediaStatus.readable),)
                if media else ()
            ),
            link_meta=LinkMeta(url="https://example.invalid/x") if link else None,
            reply_to=reply,
            forward_children=children,
        ))

    def populate(self) -> None:
        self.add(
            "m-a", text="alpha private text", sender="u_a", offset=0,
        )
        self.add(
            "m-b", kind="image", sender="u_b", offset=30 * 60,
            media=True,
        )
        self.add(
            "m-c", kind="link", sender="u_a", offset=10 * 3600 + 30 * 60,
            link=True,
        )
        self.add(
            "m-d", kind="text", sender="u_c", offset=2 * 86400,
            reply=QuoteRef("m-a", "u_a", "text", "quoted"),
        )
        child = ForwardChild(
            child_id="m-parent/f0",
            sender_pseudonym="u_child",
            sent_at=STAMP + timedelta(seconds=11 * 3600 + 30 * 60),
            kind="text",
            text="forward child",
        )
        nested = ForwardChild(
            child_id="m-parent/f0/f0",
            sender_pseudonym="u_nested",
            sent_at=STAMP + timedelta(seconds=11 * 3600 + 40 * 60),
            kind="text",
            text="nested child",
        )
        self.add(
            "m-parent", kind="chatrecord", sender="u_parent",
            offset=11 * 3600 + 30 * 60,
            children=(ForwardChild(
                child_id=child.child_id,
                sender_pseudonym=child.sender_pseudonym,
                sent_at=child.sent_at,
                kind=child.kind,
                text=child.text,
                forward_children=(nested,),
            ),),
        )

    def run_analyzer(self, *, config=None, snapshot=None, cancellation=None):
        return ActivityAnalyzer().run(
            snapshot or self.builder.build(),
            AnalysisContext(config=config or {}),
            cancellation or Cancellation(),
            ProgressReporter(lambda _value, _message: None),
        )

    def test_exact_local_time_activity(self):
        self.populate()
        activity = self.run_analyzer(config=_windows_timezone_config()).output["activity"]

        self.assertEqual(activity["messages_analyzed"], 5)
        self.assertEqual(activity["top_level_messages"], 5)
        self.assertEqual(activity["forward_child_messages"], 2)
        self.assertEqual(activity["by_kind"], {
            "chatrecord": 1, "image": 1, "link": 1, "text": 2,
        })
        self.assertEqual(activity["unique_senders"], 4)
        self.assertEqual(activity["active_days"], 2)
        self.assertEqual(activity["hour_distribution"][0], 2)
        self.assertEqual(activity["hour_distribution"][1], 1)
        self.assertEqual(activity["hour_distribution"][11], 1)
        self.assertEqual(activity["hour_distribution"][12], 1)
        self.assertEqual(activity["weekday_distribution"][4], 4)
        self.assertEqual(activity["weekday_distribution"][6], 1)
        self.assertEqual(activity["busiest_hour"], {"hour": 0, "count": 2})
        self.assertEqual(activity["busiest_weekday"], {"weekday": 4, "count": 4})
        self.assertEqual(
            activity["date_counts"],
            [{"date": "2026-01-02", "count": 4}, {"date": "2026-01-04", "count": 1}],
        )
        self.assertEqual(activity["busiest_date"], {"date": "2026-01-02", "count": 4})
        self.assertEqual(activity["media_messages"], 1)
        self.assertEqual(activity["link_messages"], 1)
        self.assertEqual(activity["forward_messages"], 1)
        self.assertEqual(activity["reply_messages"], 1)
        self.assertEqual(activity["top_senders"][0], {"sender": "u_a", "count": 2})
        self.assertEqual(activity["first_message_at"], "2026-01-01T16:30:00+00:00")
        self.assertEqual(activity["last_message_at"], "2026-01-03T16:30:00+00:00")
        self.assertEqual(activity["span_seconds"], 2 * 86400)

    def test_forward_children_can_be_included(self):
        self.populate()
        default = self.run_analyzer(config=_windows_timezone_config()).output["activity"]
        included = self.run_analyzer(
            config={**_windows_timezone_config(), "include_forward_children": True}
        ).output["activity"]
        self.assertEqual(default["messages_analyzed"], 5)
        self.assertEqual(included["messages_analyzed"], 7)
        self.assertEqual(included["by_kind"]["text"], 4)
        self.assertEqual(included["active_days"], 2)
        self.assertEqual(included["unique_senders"], 6)

    def test_bounds_and_diagnostics(self):
        self.populate()
        result = self.run_analyzer(config={
            **_windows_timezone_config(),
            "max_dates": 1,
            "max_senders": 1,
            "max_evidence_ids": 1,
        })
        activity = result.output["activity"]
        coverage = result.output["coverage"]
        self.assertEqual(len(activity["date_counts"]), 1)
        self.assertEqual(len(activity["top_senders"]), 1)
        self.assertEqual(coverage["dates_truncated"], 1)
        self.assertEqual(coverage["senders_truncated"], 3)
        self.assertEqual(coverage["evidence_ids_truncated"], 4)
        self.assertEqual(len(result.evidence_ids), 1)
        self.assertIn("dates_truncated:1", result.diagnostics)
        self.assertIn("senders_truncated:3", result.diagnostics)
        self.assertIn("evidence_ids_truncated:4", result.diagnostics)

    def test_invalid_timezone_falls_back_to_utc(self):
        builder = SnapshotBuilder(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="synthetic@chatroom",
            timezone_name="Invalid/Zone",
        )
        builder.add_message(Message(
            source_id="synthetic-source",
            account_scope="synthetic-account",
            group_id="synthetic@chatroom",
            message_id="m-1",
            sender_pseudonym="u_a",
            sent_at=STAMP,
            kind="text",
            text="text",
        ))
        result = self.run_analyzer(snapshot=builder.build())
        activity = result.output["activity"]
        self.assertTrue(activity["timezone_fallback"])
        self.assertEqual(activity["timezone_source"], "utc_fallback")
        self.assertEqual(activity["hour_distribution"][16], 1)
        self.assertIn("invalid_timezone_fallback", result.diagnostics)

        configured = self.run_analyzer(
            snapshot=builder.build(),
            config={"utc_offset_minutes": 480},
        ).output["activity"]
        self.assertFalse(configured["timezone_fallback"])
        self.assertEqual(configured["timezone_source"], "configured_offset")
        self.assertEqual(configured["hour_distribution"][0], 1)

    def test_empty_snapshot(self):
        result = self.run_analyzer()
        activity = result.output["activity"]
        self.assertEqual(activity["messages_analyzed"], 0)
        self.assertIsNone(activity["first_message_at"])
        self.assertIsNone(activity["busiest_hour"])
        self.assertEqual(result.evidence_ids, ())
        self.assertIn("empty_snapshot", result.diagnostics)

    def test_privacy_and_determinism(self):
        self.populate()
        first = self.run_analyzer()
        second = self.run_analyzer()
        self.assertEqual(
            json.dumps(first.to_dict(), ensure_ascii=False, sort_keys=True),
            json.dumps(second.to_dict(), ensure_ascii=False, sort_keys=True),
        )
        payload = json.dumps(first.to_dict(), ensure_ascii=False)
        self.assertNotIn("alpha private text", payload)
        self.assertNotIn("forward child", payload)

    def test_cancellation(self):
        self.populate()
        cancellation = Cancellation()
        cancellation.cancel()
        with self.assertRaises(AnalysisCancelled):
            self.run_analyzer(cancellation=cancellation)

    def test_config_validation(self):
        for config in (
            {"include_forward_children": "yes"},
            {"max_dates": 0},
            {"max_senders": 0},
            {"max_evidence_ids": 0},
            {"utc_offset_minutes": 2000},
            {"utc_offset_minutes": True},
        ):
            with self.subTest(config=config):
                with self.assertRaises(ValueError):
                    self.run_analyzer(config=config)


if __name__ == "__main__":
    unittest.main()
