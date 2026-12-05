"""Small numeric helpers shared by the scalar paths."""
from __future__ import annotations

import math

_EXP_MAX = 700.0  # exp(709.78) is the double-precision limit


def safe_exp(x: float) -> float:
    """exp(x) that saturates to +inf instead of raising OverflowError."""
    return math.exp(x) if x < _EXP_MAX else math.inf
