"""Workflow views and the isolated previews retained from the first UI milestone."""

from .accuraterip import AccurateRipSubmissionDialog
from .analyzing import AnalyzingDialog
from .cd_information import CDInformation, CDInformationDialog
from .compression_queue import CompressionQueueDialog, CompressionTask
from .copy_range import CopyRangeDialog
from .extraction import ExtractionDialog
from .results import AccurateRipResultsDialog, PossibleErrorsDialog, ResultsDialog
from .state import ExtractionPhase, TrackOutcome, TrackResult

__all__ = [
    "AccurateRipSubmissionDialog",
    "CDInformation",
    "CDInformationDialog",
    "AccurateRipResultsDialog",
    "AnalyzingDialog",
    "CompressionQueueDialog",
    "CompressionTask",
    "CopyRangeDialog",
    "ExtractionDialog",
    "ExtractionPhase",
    "PossibleErrorsDialog",
    "ResultsDialog",
    "TrackOutcome",
    "TrackResult",
]
