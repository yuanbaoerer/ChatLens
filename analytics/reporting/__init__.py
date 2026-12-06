"""Report narrative composition for ChatLens analytics."""
from analytics.reporting.export import (
    ExportOptions,
    RedactionPreview,
    export_report_html,
    export_report_json,
    export_report_png,
    preview_export,
    sanitize_report_for_export,
    write_report_export,
)
from analytics.reporting.quotes import SourceQuote, select_source_quotes
from analytics.reporting.report import (
    REPORT_VERSION,
    AnalysisReport,
    EvidenceRecord,
    ReportComposer,
    SectionStatus,
    TypeRepetitionMetric,
    lookup_evidence,
)
from analytics.reporting.summary import (
    SummaryComposer,
    SummaryConfig,
    SummaryGroundingError,
    SummaryInputError,
    SummaryResult,
    build_facts,
)
from analytics.reporting.topics import (
    TopicComposer,
    TopicConfig,
    TopicError,
    TopicGroundingError,
    TopicInputError,
    TopicResult,
)

__all__ = [
    "REPORT_VERSION",
    "AnalysisReport",
    "EvidenceRecord",
    "ExportOptions",
    "RedactionPreview",
    "ReportComposer",
    "SectionStatus",
    "SourceQuote",
    "SummaryComposer",
    "SummaryConfig",
    "SummaryGroundingError",
    "SummaryInputError",
    "SummaryResult",
    "TopicComposer",
    "TopicConfig",
    "TopicError",
    "TopicGroundingError",
    "TopicInputError",
    "TopicResult",
    "TypeRepetitionMetric",
    "build_facts",
    "export_report_html",
    "export_report_json",
    "export_report_png",
    "lookup_evidence",
    "preview_export",
    "sanitize_report_for_export",
    "select_source_quotes",
    "write_report_export",
]
