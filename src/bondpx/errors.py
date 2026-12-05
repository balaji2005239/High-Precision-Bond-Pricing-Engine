"""Typed errors. The engine never returns a silent NaN: it raises one of these."""
from __future__ import annotations


class BondPXError(Exception):
    """Base class for all BondPX errors."""


class ValidationError(BondPXError, ValueError):
    """Input is malformed or violates a documented constraint."""


class ScheduleError(BondPXError):
    """A cash-flow schedule cannot be built from the term sheet."""


class ConvergenceError(BondPXError):
    """A numerical solver failed to converge within its documented limits."""


class PricingError(BondPXError):
    """A price or yield is outside the range the model can represent."""


class CapacityError(BondPXError):
    """A request would exceed a documented resource limit (e.g. the batch memory budget)."""
