"""Internal exceptions for language model generation."""


class LLMInsufficientContext(Exception):
    """The model cannot answer using the supplied context."""


class LLMUnavailable(Exception):
    """The model service or its response is unavailable."""


class LLMTimeout(LLMUnavailable):
    """The model did not complete its response within the configured limit."""
