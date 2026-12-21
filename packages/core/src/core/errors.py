"""Errors raised across port boundaries."""


class IdempotencyConflictError(Exception):
    """An idempotency key was reused with a different mode or content.

    The API maps this to 409 Conflict.
    """


class QuotaExceededError(Exception):
    """A new run would exceed the per-user or the global daily limit (gate G3).

    The API maps this to 429.
    """


class KillSwitchEngagedError(Exception):
    """The kill switch is on, so no run may start (gate G3)."""


class LeaseLostError(Exception):
    """The caller no longer holds the lease on a run.

    The lease expired, another worker claimed the run or the run has finished.
    The caller must stop work and discard its result.
    """


class ScreeningUnavailableError(Exception):
    """Model Armor could not give a verdict. The gate fails closed."""
