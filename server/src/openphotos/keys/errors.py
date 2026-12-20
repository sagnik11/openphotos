"""Errors of the key lifecycle. Messages carry ids, MKIDs, versions and paths, never key bytes,
kit strings or the groups a user typed."""


class KeyLifecycleError(Exception):
    """A key operation was refused. ``code`` is stable and machine-readable; ``status`` is the HTTP
    status the API answers with."""

    def __init__(self, code: str, message: str, *, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def __repr__(self) -> str:
        return f"KeyLifecycleError(code={self.code!r}, message={self.message!r})"
