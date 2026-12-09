import re


class EmailDeliveryError(Exception):
    """A safe, machine-readable failure; never contains provider response bodies."""

    def __init__(self, code="delivery_failed", *, status_code=None, retry_after=None):
        self.code = code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,80}", code) else "provider_error"
        self.status_code = status_code
        self.retry_after = retry_after
        super().__init__(self.code)


class TemporaryEmailError(EmailDeliveryError):
    """The same message and idempotency key may be retried."""


class PermanentEmailError(EmailDeliveryError):
    """Correct configuration/message data before attempting another delivery."""
