"""Report narrative composition for ChatLens analytics."""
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
    "build_facts",
]
