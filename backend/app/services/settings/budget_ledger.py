"""Shared all-or-nothing balance arithmetic for separate budget ledgers."""

from collections.abc import Sequence
from typing import Protocol

from app.utils.errors import BusinessError


class BudgetCounter(Protocol):
    reserved_units: int
    charged_units: int
    limit_units: int


def reserve_counter_units(
    counters: Sequence[BudgetCounter],
    units: int,
    *,
    exhausted: BusinessError,
    ceilings: Sequence[int] | None = None,
) -> None:
    limits = ceilings or [counter.limit_units for counter in counters]
    if len(limits) != len(counters):
        raise ValueError("counter/ceiling lengths differ")
    if any(
        counter.reserved_units + counter.charged_units + units
        > min(counter.limit_units, limit)
        for counter, limit in zip(counters, limits, strict=True)
    ):
        raise exhausted
    for counter in counters:
        counter.reserved_units += units


def settle_counter_units(
    counters: Sequence[BudgetCounter],
    reserved: int,
    charged: int,
    *,
    inconsistent: BusinessError,
) -> None:
    if any(counter.reserved_units < reserved for counter in counters):
        raise inconsistent
    for counter in counters:
        counter.reserved_units -= reserved
        counter.charged_units += charged
