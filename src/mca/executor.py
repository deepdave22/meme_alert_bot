"""Executor interface: INTENTIONALLY NOT IMPLEMENTED.

This system is analysis software. It must never place trades, hold private keys or sign transactions.
The interface exists only to show where a future, separately reviewed phase could plug in. Every method
raises NotImplementedError. Do not implement it in this repo.
"""

from __future__ import annotations

from abc import ABC


class Executor(ABC):  # noqa: B024 - deliberately has no abstract methods to implement
    """Out of scope by design. See module docstring."""

    def buy(self, mint: str, size_sol: float) -> None:
        raise NotImplementedError("Trade execution is intentionally out of scope for this project.")

    def sell(self, mint: str, fraction: float) -> None:
        raise NotImplementedError("Trade execution is intentionally out of scope for this project.")
