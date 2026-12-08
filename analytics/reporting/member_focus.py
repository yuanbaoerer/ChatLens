"""Group-context repetition metrics focused on user-selected members.

Evaluates duplicate clusters detected across the full group snapshot while
aggregating repetition statistics and pairwise overlap strictly around the
selected sender pseudonyms (never raw nicknames or wxids).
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


def _ordered_top_members(
    cluster: Mapping[str, Any],
    top_order_by_id: Mapping[str, int],
) -> list[str]:
    seen: set[str] = set()
    candidates: list[str] = []
    rep = cluster.get("representative_evidence_id")
    if isinstance(rep, str) and rep in top_order_by_id and rep not in seen:
        seen.add(rep)
        candidates.append(rep)
    members = cluster.get("member_evidence_ids")
    if isinstance(members, Sequence) and not isinstance(members, (str, bytes)):
        for eid in members:
            if isinstance(eid, str) and eid in top_order_by_id and eid not in seen:
                seen.add(eid)
                candidates.append(eid)
    candidates.sort(key=lambda eid: top_order_by_id[eid])
    return candidates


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

    top_sender_by_id: dict[str, str] = {}
    top_order_by_id: dict[str, int] = {}
    sender_top_ids: dict[str, set[str]] = {sender: set() for sender in focus_list}

    for idx, msg in enumerate(snapshot.messages):
        top_sender_by_id[msg.message_id] = msg.sender_pseudonym
        top_order_by_id[msg.message_id] = idx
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
            ordered = _ordered_top_members(cluster, top_order_by_id)
            if len(ordered) < 2:
                continue

            dup_set = set(ordered[1:])
            sel_in_cluster = [eid for eid in ordered if top_sender_by_id[eid] in focus_set]
            has_selected_repeat = False

            for pos, eid in enumerate(ordered[1:], start=1):
                sender = top_sender_by_id[eid]
                if sender not in focus_set:
                    continue
                has_selected_repeat = True
                group_repeat_ids.add(eid)
                overall_kind_ids[kind].add(eid)
                member_group_ids[sender].add(eid)
                member_kind_ids[sender][kind].add(eid)
                append_unique(member_samples[sender], eid, _MAX_SAMPLES)

                earlier_senders = {top_sender_by_id[prev_id] for prev_id in ordered[:pos]}
                if sender in earlier_senders:
                    member_self_ids[sender].add(eid)
                if any(other in focus_set and other != sender for other in earlier_senders):
                    member_with_selected_ids[sender].add(eid)
                if any(other in focus_set for other in earlier_senders):
                    repeated_within_selected_ids.add(eid)
                else:
                    member_others_ids[sender].add(eid)
                    repeated_others_ids.add(eid)

            distinct_sel = sorted({top_sender_by_id[eid] for eid in sel_in_cluster})
            if len(sel_in_cluster) >= 2:
                shared_cluster_count += 1
                internal_duplicate_ids.update(sel_in_cluster[1:])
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
                                    eid for eid in sel_in_cluster
                                    if top_sender_by_id[eid] in (left_sender, right_sender)
                                ]
                                entry["shared_clusters"] += 1
                                entry["shared_occurrences"] += len(pair_eids)
                                entry["by_kind"][kind] += 1
                                for eid in pair_eids:
                                    append_unique(entry["sample_evidence_ids"], eid, _MAX_PAIR_SAMPLES)

            if has_selected_repeat or len(sel_in_cluster) >= 2:
                sample_ids: list[str] = []
                append_unique(sample_ids, ordered[0], _MAX_SAMPLES)
                for eid in sel_in_cluster:
                    append_unique(sample_ids, eid, _MAX_SAMPLES)
                relevant_clusters.append({
                    "cluster_id": str(cluster.get("cluster_id") or ""),
                    "kind": kind,
                    "relation": str(cluster.get("relation") or cluster.get("content_kind") or kind),
                    "scope": "within_selected" if len(sel_in_cluster) >= 2 else "against_group",
                    "occurrence_count": int(
                        cluster.get("occurrence_count")
                        or cluster.get("reuse_frequency")
                        or len(ordered)
                    ),
                    "selected_occurrence_count": len(sel_in_cluster),
                    "selected_repeat_count": sum(1 for eid in sel_in_cluster if eid in dup_set),
                    "selected_senders": distinct_sel,
                    "unique_sender_count": int(
                        cluster.get("unique_sender_count")
                        or len({top_sender_by_id[eid] for eid in ordered})
                    ),
                    "extra_label": _cluster_extra_label(kind, cluster),
                    "first_seen": cluster.get("first_seen"),
                    "last_seen": cluster.get("last_seen"),
                    "sample_evidence_ids": sample_ids,
                })

    if isinstance(short_phrase_clusters, Sequence):
        for cluster in short_phrase_clusters:
            if not isinstance(cluster, Mapping):
                continue
            ordered = _ordered_top_members(cluster, top_order_by_id)
            if len(ordered) < 2:
                continue
            for eid in ordered[1:]:
                sender = top_sender_by_id[eid]
                if sender in focus_set:
                    overall_short_ids.add(eid)
                    member_short_ids[sender].add(eid)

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
        },
        "members": members_list,
        "pairwise_overlap": pairwise_list,
        "clusters": clusters_list,
    }
