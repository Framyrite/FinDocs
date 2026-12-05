"""Application errors that carry no transport-specific status or headers."""


class ServiceError(Exception):
    def __init__(self, code: str, message: str, *, details=None, retry_after=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details
        self.retry_after = retry_after
