"""Actionable metadata errors that can be presented without transport details."""


class MetadataConfigurationError(ValueError):
    pass


class MetadataLookupError(ValueError):
    pass


class MetadataAccountRejected(MetadataConfigurationError):
    """The provider refused the account's username or password."""
