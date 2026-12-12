"""Optional opt-in AI analyzer wrappers attached by WorkflowService.

These wrappers are intentionally excluded from ``default_registry()`` so the
deterministic offline pipeline remains usable without any model provider.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from analytics.analyzer import (
    AnalysisContext,
    AnalysisResult,
    Analyzer,
    Cancellation,
    ProgressReporter,
)
from analytics.clustering.semantic import (
    SemanticClusterer,
    SemanticClusteringConfig,
    SemanticClusteringInputError,
)
from analytics.models import Snapshot
from analytics.providers.decision import DecisionPolicy, DecisionProvider
from analytics.providers.generation import GenerationProvider
from analytics.reporting.summary import SummaryComposer, SummaryConfig
from analytics.reporting.topics import TopicComposer, TopicConfig


def _context_redact_terms(context: AnalysisContext) -> tuple[str, ...]:
    raw = context.config.get("redact_terms", ())
    if isinstance(raw, str) or not isinstance(raw, Sequence):
        return ()
    return tuple(item for item in raw if isinstance(item, str))


class SemanticDecisionAnalyzer(Analyzer):
    """Service analyzer wrapping CL-09 conservative semantic clustering."""

    analyzer_id = "semantic.clustering"
    version = "2"
    prerequisites = ("text.embedding.retrieval",)
    supported_message_types = frozenset({"text"})
    estimated_workload = 4

    def __init__(
        self,
        provider: DecisionProvider,
        *,
        policy: DecisionPolicy | None = None,
        config: SemanticClusteringConfig | None = None,
    ) -> None:
        self.provider = provider
        self.policy = policy
        self.config = config or SemanticClusteringConfig()
        self._clusterer = SemanticClusterer(provider, policy=policy, config=self.config)

    def run(
        self,
        snapshot: Snapshot,
        context: AnalysisContext,
        cancellation: Cancellation,
        progress: ProgressReporter,
    ) -> AnalysisResult:
        cancellation.check()
        progress(0.1, "loading retrieval candidates")
        retrieval_output = context.stage_outputs.get("text.embedding.retrieval")
        if retrieval_output is None:
            raise SemanticClusteringInputError("missing text.embedding.retrieval output")
        effective_config = self.config
        if not effective_config.redact_terms:
            terms = _context_redact_terms(context)
            if terms:
                effective_config = replace(effective_config, redact_terms=terms)
        clusterer = (
            self._clusterer
            if effective_config is self.config
            else SemanticClusterer(self.provider, policy=self.policy, config=effective_config)
        )
        progress(0.25, "evaluating semantic candidates")
        result = clusterer.run(
            snapshot,
            retrieval_output,
            cancellation=cancellation,
        )
        progress(0.95, "finalizing semantic clusters")
        return AnalysisResult(
            output=result.to_dict(),
            evidence_ids=result.evidence_ids,
            diagnostics=result.diagnostics,
        )


class SummaryAnalyzer(Analyzer):
    """Service analyzer wrapping CL-06 grounded objective and roast summaries."""

    analyzer_id = "narrative.summary"
    version = "1"
    prerequisites = ("activity.stats", "media.duplicates", "text.links.duplicates")
    supported_message_types = frozenset()
    estimated_workload = 5

    def __init__(
        self,
        provider: GenerationProvider,
        *,
        config: SummaryConfig | None = None,
        include_style: bool = True,
    ) -> None:
        if config is not None and not isinstance(config, SummaryConfig):
            raise TypeError("config must be a SummaryConfig or None")
        if not isinstance(include_style, bool):
            raise TypeError("include_style must be a boolean")
        self.provider = provider
        self.config = config or SummaryConfig()
        self.include_style = include_style

    def run(
        self,
        snapshot: Snapshot,
        context: AnalysisContext,
        cancellation: Cancellation,
        progress: ProgressReporter,
    ) -> AnalysisResult:
        cancellation.check()
        progress(0.15, "preparing redacted summary context")
        effective_config = self.config
        if not effective_config.redact_terms:
            terms = _context_redact_terms(context)
            if terms:
                effective_config = replace(effective_config, redact_terms=terms)
        composer = SummaryComposer(self.provider, config=effective_config)
        progress(0.20, "composing objective and roast summary")
        result = composer.compose(
            snapshot,
            analyzer_outputs=context.stage_outputs,
            include_style=self.include_style,
            cancellation=cancellation,
            progress=progress,
        )
        progress(0.95, "finalizing summary")
        return AnalysisResult(
            output=result.to_dict(),
            evidence_ids=result.evidence_ids,
            diagnostics=result.diagnostics,
        )


class TopicAnalyzer(Analyzer):
    """Service analyzer wrapping CL-10 evidence-backed topic labeling."""

    analyzer_id = "narrative.topics"
    version = "1"
    prerequisites = ("activity.stats", "text.links.duplicates")
    supported_message_types = frozenset()
    estimated_workload = 4

    def __init__(
        self,
        provider: GenerationProvider,
        *,
        config: TopicConfig | None = None,
    ) -> None:
        if config is not None and not isinstance(config, TopicConfig):
            raise TypeError("config must be a TopicConfig or None")
        self.provider = provider
        self.config = config or TopicConfig()

    def run(
        self,
        snapshot: Snapshot,
        context: AnalysisContext,
        cancellation: Cancellation,
        progress: ProgressReporter,
    ) -> AnalysisResult:
        cancellation.check()
        progress(0.15, "preparing redacted topic chunks")
        effective_config = self.config
        if not effective_config.redact_terms:
            terms = _context_redact_terms(context)
            if terms:
                effective_config = replace(effective_config, redact_terms=terms)
        composer = TopicComposer(self.provider, config=effective_config)
        progress(0.20, "labeling conversation topics")
        result = composer.compose(
            snapshot,
            analyzer_outputs=context.stage_outputs,
            cancellation=cancellation,
            progress=progress,
        )
        progress(0.95, "finalizing topics")
        return AnalysisResult(
            output=result.to_dict(),
            evidence_ids=result.evidence_ids,
            diagnostics=result.diagnostics,
        )
