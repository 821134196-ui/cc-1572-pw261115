"""The three replay scenarios from the task brief.

All times in ms. Shared shape: cap baseline 6, short reservation R=2,
6 long arrivals so the borrow policy actually loans the two reserved slots
(under fixed only the 4 long-partition slots are used; the 2 reserved slots
stay idle and the extra longs queue).

1. ``burst``   - small-request burst while longs are borrowing reserved slots.
2. ``interrupt`` - hard long-stream interruption + resume, with short bursts
                  before the outage and right after recovery.
3. ``capdrop`` - downstream concurrency cap 6 -> 3 -> 6 with short traffic
                  straddling the shrink and recovery.
"""
from __future__ import annotations

from .model import CapStep, Outage, Scenario, ShortArrival, LongArrival

HORIZON_MS = 1300
CAP_BASE = 6
CAP_LOW = 3
R = 2


def burst_scenario() -> Scenario:
    """小请求突发: 12 simultaneous short requests at t=50."""
    return Scenario(
        key="burst",
        title="Small-request burst",
        description=(
            "Six 8 MiB long streams start at t=0 (borrow fills all 6 slots, "
            "two via reserved-slot loans). At t=50 a burst of 12 short "
            "requests arrives. Fixed keeps 2 dedicated short slots; borrow "
            "must reclaim the 2 loaned slots at the next segment boundary."
        ),
        horizon_ms=HORIZON_MS,
        cap_trace=(CapStep(0, CAP_BASE),),
        shorts=(ShortArrival(at=50, count=12),),
        longs=(LongArrival(at=0, count=6),),
    )


def interrupt_scenario() -> Scenario:
    """长流中断续传: hard reset of all long connections at t=201, recovery t=231."""
    return Scenario(
        key="interrupt",
        title="Long-stream interruption and resume",
        description=(
            "Six long streams run; a hard downstream interruption resets all "
            "active long connections at t=201 (mid-segment) and the long path "
            "recovers at t=231, after which streams resume from their last "
            "segment boundary. A 4-short burst at t=180 and an 8-short burst "
            "at t=235 bracket the outage."
        ),
        horizon_ms=HORIZON_MS,
        cap_trace=(CapStep(0, CAP_BASE),),
        shorts=(
            ShortArrival(at=180, count=4),
            ShortArrival(at=235, count=8),
        ),
        longs=(LongArrival(at=0, count=6),),
        outages=(Outage(at=201, resume=231),),
    )


def capdrop_scenario() -> Scenario:
    """下游降容: cap 6 -> 3 at t=123 (mid-segment phase), back to 6 at t=320."""
    return Scenario(
        key="capdrop",
        title="Downstream capacity reduction",
        description=(
            "Downstream concurrency cap drops 6 -> 3 at t=123 (a mid-segment "
            "instant) and recovers to 6 at t=320. Short traffic: 2 at t=90, "
            "3 at t=124 (right at the shrink), 4 at t=200, 2 at t=260. "
            "Fixed hard-evicts excess longs immediately; borrow drains them "
            "at segment boundaries."
        ),
        horizon_ms=HORIZON_MS,
        cap_trace=(
            CapStep(0, CAP_BASE),
            CapStep(123, CAP_LOW),
            CapStep(320, CAP_BASE),
        ),
        shorts=(
            ShortArrival(at=90, count=2),
            ShortArrival(at=124, count=3),
            ShortArrival(at=200, count=4),
            ShortArrival(at=260, count=2),
        ),
        longs=(LongArrival(at=0, count=6),),
    )


SCENARIO_FACTORIES = {
    "burst": burst_scenario,
    "interrupt": interrupt_scenario,
    "capdrop": capdrop_scenario,
}


def all_scenarios() -> list[Scenario]:
    return [burst_scenario(), interrupt_scenario(), capdrop_scenario()]
