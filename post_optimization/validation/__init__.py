"""Shared exception for CBS request and response conversion checks."""


class CBSResponseConversionError(ValueError):
    """CBS calculations exist but cannot be converted to a valid configuration."""
