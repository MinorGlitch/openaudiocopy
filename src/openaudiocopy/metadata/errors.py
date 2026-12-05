"""Actionable metadata errors that can be presented without transport details."""


class MetadataConfigurationError(ValueError):
    pass


class MetadataLookupError(ValueError):
    pass


class MetadataAccountRejected(MetadataConfigurationError):
    """The provider refused the account's username or password."""


class SubmissionRefused(ValueError):
    """The CD information cannot be submitted as it is; the message says why."""


class SubmissionRejected(Exception):
    """The provider answered a submission with an error; the message is its."""
