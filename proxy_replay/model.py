"""Domain model: replay scenarios, connection records and metrics."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .config import SimConfig


# ---------------------------------------------------------------------------
# Scenario definition (a deterministic trace replayed under each policy)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ShortArrival:
    at: int            # arrival time, ms
    count: int = 1     # simultaneous burst size
    size_bytes: Optional[int] = None  # override config.short_bytes


@dataclass(frozen=True)
class LongArrival:
    at: int
    count: int = 1
    bytes_total: Optional[int] = None  # override default long size


@dataclass(frozen=True)
class CapStep:
    at: int
    cap: int


@dataclass(frozen=True)
class Outage:
    """Hard interruption of long connections at `at`; long path resumes at `resume`."""
    at: int
    resume: int


@dataclass(frozen=True)
class Scenario:
    key: str
    title: str
    description: str
    horizon_ms: int
    cap_trace: tuple[CapStep, ...]          # initial cap is the first step at t=0
    shorts: tuple[ShortArrival, ...]
    longs: tuple[LongArrival, ...]
    outages: tuple[Outage, ...] = ()
    long_bytes: int = 8 * 1024 * 1024      # 8 MiB default long transfer

    def cap_at(self, t: int) -> int:
        cap = self.cap_trace[0].cap
        for step in self.cap_trace:
            if step.at <= t:
                cap = step.cap
            else:
                break
        return cap


# ---------------------------------------------------------------------------
# Per-connection / per-event accounting records
# ---------------------------------------------------------------------------

@dataclass
class ShortRecord:
    sid: str
    arrival: int
    admitted: Optional[int] = None
    completed: Optional[int] = None
    wait_ms: Optional[int] = None
    slot_kind: Optional[str] = None        # 'reserved' | 'base'


@dataclass
class LongRecord:
    lid: str
    arrival: int
    bytes_total: int
    checkpoint_bytes: int = 0               # last fully acknowledged segment boundary
    delivered_bytes: int = 0               # payload bytes committed at boundaries
    retransmit_bytes: int = 0              # extra bytes re-sent after kills
    interruptions: int = 0
    admitted_at: Optional[int] = None
    completed_at: Optional[int] = None
    # internal scheduler state
    active: bool = False
    release_pending: bool = False           # must hand slot back at next boundary
    release_reason: Optional[str] = None
    segment_done_at: Optional[int] = None  # scheduled SEG_DONE time
    current_seg_started_at: Optional[int] = None
    phase_segments: int = 0                # segments currently/last in flight index


@dataclass
class RetransmitEvent:
    t: int
    lid: str
    reason: str                            # 'cap_evict' | 'outage_reset'
    bytes_retransmitted: int


@dataclass
class TimelineEvent:
    t: int
    kind: str
    detail: str


@dataclass
class Metrics:
    policy: str
    scenario: str
    short_count: int = 0
    short_wait_max_ms: Optional[float] = None
    short_wait_p95_ms: Optional[float] = None
    short_wait_p99_ms: Optional[float] = None
    short_wait_mean_ms: Optional[float] = None
    short_sla_breaches: int = 0
    long_count: int = 0
    long_completed: int = 0
    long_retransmit_bytes: int = 0
    long_retransmit_events: int = 0
    long_payload_bytes: int = 0           # unique requested long payload
    long_delivered_bytes: int = 0         # committed payload by horizon
    long_retransmit_ratio: float = 0.0
    long_makespan_ms: Optional[int] = None
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class RunResult:
    scenario: Scenario
    policy: str
    config: SimConfig
    metrics: Metrics
    shorts: list[ShortRecord] = field(default_factory=list)
    longs: list[LongRecord] = field(default_factory=list)
    retransmits: list[RetransmitEvent] = field(default_factory=list)
    timeline: list[TimelineEvent] = field(default_factory=list)
