"""Multi-strategy YouTube transcript extraction package."""

from app.services.transcripts.extraction.cache_repository import (
    TranscriptCacheRepository,
    cache_row_to_extracted,
)
from app.services.transcripts.extraction.errors import (
    KNOWN_ERROR_CODES,
    ExtractionError,
    FailureCategory,
    classify_failure_category,
    classify_status,
    format_user_facing_extraction_error,
    is_permanent_code,
    is_permanent_status,
    is_temporary_status,
    select_dominant_failure,
    should_retry_same_provider,
    should_try_next_provider,
)
from app.services.transcripts.extraction.models import (
    ExtractedSegment,
    ExtractedVideo,
    QualityClassification,
    TranscriptQuality,
    TranscriptStatus,
    VideoMetadataLite,
)
from app.services.transcripts.extraction.node_runner import NodeExtractorRunner
from app.services.transcripts.extraction.service import TranscriptExtractionService
from app.services.transcripts.extraction.strategies import (
    ExternalTranscriptStrategy,
    ExtractionStrategy,
    OEmbedClient,
    PythonTranscriptApiStrategy,
    YoutubeiJsStrategy,
    YoutubeTranscriptStrategy,
)
from app.services.transcripts.extraction.validation import (
    ValidationThresholds,
    assess_transcript_quality,
    validate_extracted,
)

__all__ = [
    "KNOWN_ERROR_CODES",
    "ExternalTranscriptStrategy",
    "ExtractedSegment",
    "ExtractedVideo",
    "ExtractionError",
    "ExtractionStrategy",
    "FailureCategory",
    "NodeExtractorRunner",
    "OEmbedClient",
    "PythonTranscriptApiStrategy",
    "QualityClassification",
    "TranscriptCacheRepository",
    "TranscriptExtractionService",
    "TranscriptQuality",
    "TranscriptStatus",
    "ValidationThresholds",
    "VideoMetadataLite",
    "YoutubeTranscriptStrategy",
    "YoutubeiJsStrategy",
    "assess_transcript_quality",
    "cache_row_to_extracted",
    "classify_failure_category",
    "classify_status",
    "format_user_facing_extraction_error",
    "is_permanent_code",
    "is_permanent_status",
    "is_temporary_status",
    "select_dominant_failure",
    "should_retry_same_provider",
    "should_try_next_provider",
    "validate_extracted",
]
