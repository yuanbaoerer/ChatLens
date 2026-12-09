"""Group-context repetition metrics focused on user-selected members.

Evaluates duplicate clusters detected across the full group snapshot while
aggregating repetition statistics and pairwise overlap strictly around the
selected sender pseudonyms (never raw nicknames or wxids).

Forwarded child evidence is collapsed onto its top-level ``chatrecord`` owner
so one forwarded bundle counts once and repetition is attributed to the member
who sent the bundle, matching the analyzers' ``top_evidence_id`` behavior.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from analytics.models import Snapshot

_MAX_FOCUS_SENDERS = 50
_MAX_SAMPLES = 8
_MAX_PAIR_SAMPLES = 6
_MAX_PAIRWISE = 30
_MAX_CLUSTERS = 20
_CLUSTER_KIND_SOURCES = (
    ("media", "media"),
    ("forward", "forwards"),
    ("link", "links"),
    ("text", "text"),
    ("semantic", "semantic"),
)


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return numerator / denominator


def _zero_kind_counts() -> dict[str, int]:
    return {"media": 0, "forward": 0, "link": 0, "text": 0, "semantic": 0}


def _build_evidence_owner_index(
    snapshot: Snapshot,
) -> tuple[dict[str, str], dict[str, int], dict[str, str]]:
    """Map every evidence ID to its top-level message, order and sender.

    Forwarded child evidence belongs to the top-level ``chatrecord`` message
    that carried it. Repetition is attributed to that message's sender, the
    same owner the analyzers use when they deduplicate by ``top_evidence_id``.
    """
    owner_by_evidence: dict[str, str] = {}
    order_by_owner: dict[str, int] = {}
    sender_by_owner: dict[str, str] = {}
    for index, message in enumerate(snapshot.messages):
        owner_by_evidence[message.message_id] = message.message_id
        order_by_owner[message.message_id] = index
        sender_by_owner[message.message_id] = message.sender_pseudonym

    for message in snapshot.messages:
        stack = list(message.forward_children)
        while stack:
            child = stack.pop()
            if child.child_id and child.child_id not in owner_by_evidence:
                owner_by_evidence[child.child_id] = message.message_id
            stack.extend(child.forward_children)
    return owner_by_evidence, order_by_owner, sender_by_owner


def _ordered_owner_members(
    cluster: Mapping[str, Any],
    owner_by_evidence: Mapping[str, str],
    order_by_owner: Mapping[str, int],
) -> list[tuple[str, str]]:
    """Return ``(owner_id, original_evidence_id)`` in top-level order.

    Nested forwarded evidence is collapsed onto its top-level owner so one
    forwarded bundle counts once, while the original child ID is retained for
    local evidence drill-down.
    """
    seen_evidence: set[str] = set()
    candidates: list[tuple[str, str]] = []
    raw_ids: list[str] = []
    rep = cluster.get("representative_evidence_id")
    if isinstance(rep, str):
        raw_ids.append(rep)
    members = cluster.get("member_evidence_ids")
    if isinstance(members, Sequence) and not isinstance(members, (str, bytes)):
        raw_ids.extend(item for item in members if isinstance(item, str))

    for evidence_id in raw_ids:
        if evidence_id in seen_evidence:
            continue
        owner_id = owner_by_evidence.get(evidence_id)
        if owner_id is None:
            continue
        seen_evidence.add(evidence_id)
        candidates.append((owner_id, evidence_id))
    candidates.sort(key=lambda item: order_by_owner[item[0]])

    owners: list[tuple[str, str]] = []
    seen_owners: set[str] = set()
    for owner_id, evidence_id in candidates:
        if owner_id in seen_owners:
            continue
        seen_owners.add(owner_id)
        owners.append((owner_id, evidence_id))
    return owners


def _cluster_extra_label(kind: str, cluster: Mapping[str, Any]) -> str | None:
    if kind == "link":
        url = cluster.get("canonical_url")
        if isinstance(url, str) and url:
            return url
    elif kind == "forward":
        item_count = cluster.get("item_count")
        if isinstance(item_count, int) and not isinstance(item_count, bool) and item_count > 0:
            return f"整包含 {item_count} 条转发项"
    return None


def compute_member_focus(
    snapshot: Snapshot,
    *,
    duplicate_clusters: Mapping[str, Sequence[Mapping[str, Any]]],
    short_phrase_clusters: Sequence[Mapping[str, Any]],
    focus_senders: Sequence[str],
    eligible_top_ids: set[str] | frozenset[str],
    analyzed_top_ids: set[str] | frozenset[str],
) -> dict[str, Any]:
    """Compute full-group-context repetition stats focused on ``focus_senders``."""
    if not isinstance(snapshot, Snapshot):
        raise TypeError("snapshot must be a Snapshot")

    focus_list = tuple(
        dict.fromkeys(
            sender.strip()
            for sender in focus_senders
            if isinstance(sender, str) and sender.strip() and sender.strip() != "system"
        )
    )[:_MAX_FOCUS_SENDERS]
    focus_set = set(focus_list)

    owner_by_evidence, order_by_owner, sender_by_owner = _build_evidence_owner_index(snapshot)
    sender_top_ids: dict[str, set[str]] = {sender: set() for sender in focus_list}

    for msg in snapshot.messages:
        if msg.sender_pseudonym in sender_top_ids:
            sender_top_ids[msg.sender_pseudonym].add(msg.message_id)

    selected_top_ids = {
        msg.message_id for msg in snapshot.messages if msg.sender_pseudonym in focus_set
    }
    selected_eligible_ids = selected_top_ids & set(eligible_top_ids)
    selected_analyzed_ids = selected_top_ids & set(analyzed_top_ids)

    group_repeat_ids: set[str] = set()
    repeated_others_ids: set[str] = set()
    repeated_within_selected_ids: set[str] = set()
    internal_duplicate_ids: set[str] = set()
    overall_kind_ids: dict[str, set[str]] = {key: set() for key in _zero_kind_counts()}
    shared_cluster_count = 0
    cross_member_shared_clusters = 0

    member_group_ids: dict[str, set[str]] = {sender: set() for sender in focus_list}
    member_self_ids: dict[str, set[str]] = {sender: set() for sender in focus_list}
    member_with_selected_ids: dict[str, set[str]] = {sender: set() for sender in focus_list}
    member_others_ids: dict[str, set[str]] = {sender: set() for sender in focus_list}
    member_kind_ids: dict[str, dict[str, set[str]]] = {
        sender: {key: set() for key in _zero_kind_counts()} for sender in focus_list
    }
    member_samples: dict[str, list[str]] = {sender: [] for sender in focus_list}
    member_short_ids: dict[str, set[str]] = {sender: set() for sender in focus_list}
    overall_short_ids: set[str] = set()

    pair_state: dict[tuple[str, str], dict[str, Any]] = {}
    relevant_clusters: list[dict[str, Any]] = []
    track_pairwise = len(focus_list) <= 10

    def append_unique(bucket: list[str], value: str, cap: int) -> None:
        if value not in bucket and len(bucket) < cap:
            bucket.append(value)

    for kind, source_key in _CLUSTER_KIND_SOURCES:
        clusters = duplicate_clusters.get(source_key, ())
        if not isinstance(clusters, Sequence):
            continue
        for cluster in clusters:
            if not isinstance(cluster, Mapping):
                continue
            if kind == "semantic" and cluster.get("review_required"):
                continue
            ordered = _ordered_owner_members(cluster, owner_by_evidence, order_by_owner)
            if len(ordered) < 2:
                continue

            ordered_owners = [owner_id for owner_id, _ in ordered]
            raw_by_owner = {owner_id: evidence_id for owner_id, evidence_id in ordered}
            selected_owners = [
                owner_id for owner_id in ordered_owners
                if sender_by_owner[owner_id] in focus_set
            ]
            # A cluster only exists because an analyzer inspected these owners;
            # include them in the focused denominator even when the source stage
            # reported the evidence through a forwarded child ID.
            selected_analyzed_ids.update(selected_owners)
            dup_set = set(ordered_owners[1:])
            has_selected_repeat = False

            for pos, owner_id in enumerate(ordered_owners[1:], start=1):
                sender = sender_by_owner[owner_id]
                if sender not in focus_set:
                    continue
                has_selected_repeat = True
                group_repeat_ids.add(owner_id)
                overall_kind_ids[kind].add(owner_id)
                member_group_ids[sender].add(owner_id)
                member_kind_ids[sender][kind].add(owner_id)
                append_unique(member_samples[sender], raw_by_owner[owner_id], _MAX_SAMPLES)

                earlier_senders = {
                    sender_by_owner[prev_id] for prev_id in ordered_owners[:pos]
                }
                if sender in earlier_senders:
                    member_self_ids[sender].add(owner_id)
                if any(other in focus_set and other != sender for other in earlier_senders):
                    member_with_selected_ids[sender].add(owner_id)
                if any(other in focus_set for other in earlier_senders):
                    repeated_within_selected_ids.add(owner_id)
                else:
                    member_others_ids[sender].add(owner_id)
                    repeated_others_ids.add(owner_id)

            distinct_sel = sorted({sender_by_owner[owner_id] for owner_id in selected_owners})
            if len(selected_owners) >= 2:
                shared_cluster_count += 1
                internal_duplicate_ids.update(selected_owners[1:])
                if len(distinct_sel) >= 2:
                    cross_member_shared_clusters += 1
                    if track_pairwise:
                        for i, left_sender in enumerate(distinct_sel):
                            for right_sender in distinct_sel[i + 1:]:
                                pair_key = (left_sender, right_sender)
                                entry = pair_state.get(pair_key)
                                if entry is None:
                                    entry = {
                                        "left_sender": left_sender,
                                        "right_sender": right_sender,
                                        "shared_clusters": 0,
                                        "shared_occurrences": 0,
                                        "by_kind": _zero_kind_counts(),
                                        "sample_evidence_ids": [],
                                    }
                                    pair_state[pair_key] = entry
                                pair_eids = [
                                    raw_by_owner[owner_id] for owner_id in selected_owners
                                    if sender_by_owner[owner_id] in (left_sender, right_sender)
                                ]
                                entry["shared_clusters"] += 1
                                entry["shared_occurrences"] += len(pair_eids)
                                entry["by_kind"][kind] += 1
                                for eid in pair_eids:
                                    append_unique(entry["sample_evidence_ids"], eid, _MAX_PAIR_SAMPLES)

            if has_selected_repeat or len(selected_owners) >= 2:
                sample_ids: list[str] = []
                append_unique(sample_ids, raw_by_owner[ordered_owners[0]], _MAX_SAMPLES)
                for owner_id in selected_owners:
                    append_unique(sample_ids, raw_by_owner[owner_id], _MAX_SAMPLES)
                relevant_clusters.append({
                    "cluster_id": str(cluster.get("cluster_id") or ""),
                    "kind": kind,
                    "relation": str(cluster.get("relation") or cluster.get("content_kind") or kind),
                    "scope": "within_selected" if len(selected_owners) >= 2 else "against_group",
                    "occurrence_count": int(
                        cluster.get("occurrence_count")
                        or cluster.get("reuse_frequency")
                        or len(ordered)
                    ),
                    "selected_occurrence_count": len(selected_owners),
                    "selected_repeat_count": sum(
                        1 for owner_id in selected_owners if owner_id in dup_set
                    ),
                    "selected_senders": distinct_sel,
                    "unique_sender_count": len({
                        sender_by_owner[owner_id] for owner_id in ordered_owners
                    }),
                    "extra_label": _cluster_extra_label(kind, cluster),
                    "first_seen": cluster.get("first_seen"),
                    "last_seen": cluster.get("last_seen"),
                    "sample_evidence_ids": sample_ids,
                })

    if isinstance(short_phrase_clusters, Sequence):
        for cluster in short_phrase_clusters:
            if not isinstance(cluster, Mapping):
                continue
            ordered = _ordered_owner_members(cluster, owner_by_evidence, order_by_owner)
            if len(ordered) < 2:
                continue
            for owner_id, _evidence_id in ordered[1:]:
                sender = sender_by_owner[owner_id]
                if sender in focus_set:
                    overall_short_ids.add(owner_id)
                    member_short_ids[sender].add(owner_id)

    repeated_others_ids -= repeated_within_selected_ids

    members_list: list[dict[str, Any]] = []
    for sender in focus_list:
        m_top = sender_top_ids[sender]
        m_eligible = m_top & selected_eligible_ids
        m_analyzed = m_top & selected_analyzed_ids
        m_group = member_group_ids[sender]
        m_others = member_others_ids[sender] - (member_self_ids[sender] | member_with_selected_ids[sender])
        members_list.append({
            "sender_pseudonym": sender,
            "total_messages": len(m_top),
            "eligible_messages": len(m_eligible),
            "analyzed_messages": len(m_analyzed),
            "group_repeat_count": len(m_group),
            "group_duplicate_rate": _rate(len(m_group), len(m_analyzed)),
            "self_repeat_count": len(member_self_ids[sender]),
            "with_selected_repeat_count": len(member_with_selected_ids[sender]),
            "against_others_repeat_count": len(m_others),
            "by_kind": {k: len(ids) for k, ids in member_kind_ids[sender].items()},
            "short_phrase_repeats": len(member_short_ids[sender]),
            "sample_evidence_ids": member_samples[sender],
        })
    members_list.sort(
        key=lambda item: (-item["group_repeat_count"], -item["total_messages"], item["sender_pseudonym"])
    )

    pairwise_all = sorted(
        pair_state.values(),
        key=lambda item: (
            -item["shared_clusters"],
            -item["shared_occurrences"],
            item["left_sender"],
            item["right_sender"],
        ),
    )
    pairwise_truncated = len(pairwise_all) > _MAX_PAIRWISE
    pairwise_list = pairwise_all[:_MAX_PAIRWISE]

    clusters_truncated = len(relevant_clusters) > _MAX_CLUSTERS
    relevant_clusters.sort(
        key=lambda item: (
            item["scope"] != "within_selected",
            -item["selected_occurrence_count"],
            -item["occurrence_count"],
            item["cluster_id"],
        )
    )
    clusters_list = relevant_clusters[:_MAX_CLUSTERS]

    overall_by_kind = {k: len(ids) for k, ids in overall_kind_ids.items()}

    return {
        "mode": "group_context",
        "selected_senders": list(focus_list),
        "summary": {
            "selected_member_count": len(focus_list),
            "selected_top_level_messages": len(selected_top_ids),
            "selected_eligible_messages": len(selected_eligible_ids),
            "selected_analyzed_messages": len(selected_analyzed_ids),
            "group_repeat_messages": len(group_repeat_ids),
            "group_duplicate_rate": _rate(len(group_repeat_ids), len(selected_analyzed_ids)),
            "repeated_others_messages": len(repeated_others_ids),
            "repeated_within_selected_messages": len(repeated_within_selected_ids),
            "internal_duplicate_messages": len(internal_duplicate_ids),
            "internal_duplicate_rate": _rate(len(internal_duplicate_ids), len(selected_analyzed_ids)),
            "shared_clusters": shared_cluster_count,
            "cross_member_shared_clusters": cross_member_shared_clusters,
            "short_phrase_repeats": len(overall_short_ids),
            "by_kind": overall_by_kind,
            "pairwise_skipped": not track_pairwise,
            "pairwise_truncated": pairwise_truncated,
            "clusters_truncated": clusters_truncated,
        },
        "members": members_list,
        "pairwise_overlap": pairwise_list,
        "clusters": clusters_list,
    }
