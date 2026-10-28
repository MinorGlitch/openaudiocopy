"""Actionable metadata errors that can be presented without transport details."""


class MetadataConfigurationError(ValueError):
    pass


class MetadataLookupError(ValueError):
    pass
