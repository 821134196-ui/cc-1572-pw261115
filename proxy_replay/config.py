"""Configuration for the local transport-proxy replay.

All timing is integer milliseconds (1 tick = 1 ms) so every replay is
deterministic and reproducible. Byte rates are expressed as bytes per ms.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SimConfig:
    # --- segment / transfer shape -----------------------------------------
    seg_bytes: int = 64 * 1024          # one long-transfer segment (boundary unit)
    rate_b_per_ms: int = 16 * 1024      # per-downstream-slot rate: 16 MiB/s
    short_bytes: int = 16 * 1024        # a "short" request+response transfer

    # --- credit reservation ------------------------------------------------
    reserved_r: int = 2                 # slots earmarked for short connections

    # --- metric thresholds -------------------------------------------------
    # Uncontended short service is short_bytes/rate = 1 ms with the defaults;
    # 5 ms is the "must finish quickly" SLA (5x baseline service).
    short_sla_ms: int = 5

    def __post_init__(self) -> None:
        if self.seg_bytes <= 0 or self.rate_b_per_ms <= 0:
            raise ValueError("segment size and rate must be positive")
        if self.short_bytes <= 0 or self.reserved_r < 0:
            raise ValueError("bad short/reservation config")

    @property
    def seg_ticks(self) -> int:
        """Service time of one segment in ms (exact for the chosen defaults)."""
        q, rem = divmod(self.seg_bytes, self.rate_b_per_ms)
        if rem:
            raise ValueError(
                f"seg_bytes {self.seg_bytes} not divisible by rate "
                f"{self.rate_b_per_ms} B/ms; choose a divisible pair"
            )
        return q

    @property
    def short_ticks(self) -> int:
        q, rem = divmod(self.short_bytes, self.rate_b_per_ms)
        if rem:
            raise ValueError(
                f"short_bytes {self.short_bytes} not divisible by rate "
                f"{self.rate_b_per_ms} B/ms"
            )
        return q


POLICY_FIXED = "fixed"        # 固定预留: R slots partitioned for shorts, never lent
POLICY_BORROW = "borrow"      # 可回收借用: reserved slots lent to longs, reclaimed at boundary
POLICIES = (POLICY_FIXED, POLICY_BORROW)
