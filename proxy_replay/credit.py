"""Concurrency-credit book: the proxy control plane's slot accounting.

Two policies share the same book:

* ``fixed`` (固定预留): ``reserved_r`` downstream slots are partitioned for
  short connections and are *never* lent to longs. Longs may hold at most
  ``cap - reserved`` slots. A cap shrink immediately evicts excess long
  holders (hard preemption -> the in-flight segment is lost).

* ``borrow`` (可回收借用): the same ``reserved_r`` slots are earmarked for
  shorts but, when idle, may be loaned to longs (tagged ``loan=True``). When
  shorts need capacity the loaned holders are asked to release; the engine
  only frees the permit at a segment boundary. A cap shrink likewise asks
  excess longs to drain at their next boundary instead of killing them.

The book knows nothing about time or bytes; the engine drives the segment
state machine and performs the actual eviction / boundary release.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .config import POLICY_BORROW, POLICY_FIXED


@dataclass
class HolderCredit:
    holder: str
    kind: str            # 'short' | 'long'
    loan: bool = False   # long using a borrowed reserved slot (borrow policy only)


@dataclass
class CapDecision:
    evict_now: list[str] = field(default_factory=list)
    release_at_boundary: list[str] = field(default_factory=list)


class CreditBook:
    def __init__(self, policy: str, reserved_r: int):
        if policy not in (POLICY_FIXED, POLICY_BORROW):
            raise ValueError(f"unknown policy {policy!r}")
        self.policy = policy
        self.reserved_r = reserved_r
        self.cap = 0
        self.holders: dict[str, HolderCredit] = {}

    # -- capacity -----------------------------------------------------------
    def set_initial_cap(self, cap: int) -> None:
        self.cap = cap

    def reserve_target(self) -> int:
        """Slots conceptually reserved for shorts under the current cap."""
        return min(self.reserved_r, self.cap)

    def long_keep_max(self, short_held: int = 0) -> int:
        """How many long holders the steady partition allows."""
        reserve = max(self.reserve_target(), short_held)
        return max(0, self.cap - reserve)

    def apply_cap(self, new_cap: int) -> CapDecision:
        """Recompute the partition after a downstream cap change.

        Fixed policy returns holders to evict *immediately*; borrow policy
        returns holders that must hand their permit back at the next segment
        boundary.
        """
        if new_cap < 0:
            raise ValueError("cap must be non-negative")
        self.cap = new_cap
        decision = CapDecision()
        long_ids = [hid for hid, c in self.holders.items() if c.kind == "long"]
        short_held = sum(1 for c in self.holders.values() if c.kind == "short")
        keep_max = self.long_keep_max(short_held)

        if self.policy == POLICY_FIXED:
            decision.evict_now = long_ids[keep_max:]
        else:
            # Graceful drain: keep the first ``keep_max`` long holders in
            # admission order; every other long releases at a boundary.
            decision.release_at_boundary = long_ids[keep_max:]
        return decision

    # -- allocation ---------------------------------------------------------
    def _free_count(self) -> int:
        return self.cap - len(self.holders)

    def try_acquire_short(self, holder_id: str) -> bool:
        """Shorts are work-conserving: take any free permit."""
        if holder_id in self.holders:
            return True
        if self._free_count() <= 0:
            return False
        self.holders[holder_id] = HolderCredit(holder=holder_id, kind="short")
        return True

    def try_acquire_long(self, holder_id: str) -> bool:
        if holder_id in self.holders:
            return True
        if self._free_count() <= 0:
            return False
        long_held = sum(1 for c in self.holders.values() if c.kind == "long")
        base_held = sum(
            1 for c in self.holders.values() if c.kind == "long" and not c.loan
        )
        loan_held = long_held - base_held
        base_quota = max(0, self.cap - self.reserve_target())

        if self.policy == POLICY_FIXED:
            # Longs never touch the reserved partition.
            if long_held >= base_quota:
                return False
            self.holders[holder_id] = HolderCredit(
                holder=holder_id, kind="long", loan=False
            )
            return True

        # Borrow policy: fill the long base partition first, then loan idle
        # reserved slots (the engine only calls this with no short waiting).
        if base_held < base_quota:
            self.holders[holder_id] = HolderCredit(
                holder=holder_id, kind="long", loan=False
            )
            return True
        if loan_held < self.reserve_target():
            self.holders[holder_id] = HolderCredit(
                holder=holder_id, kind="long", loan=True
            )
            return True
        return False

    def reclaim_loans(self) -> list[str]:
        """Return loaned-reserve long holders that must release at boundary."""
        return [
            hid
            for hid, c in self.holders.items()
            if c.kind == "long" and c.loan
        ]

    def release(self, holder_id: str) -> Optional[HolderCredit]:
        return self.holders.pop(holder_id, None)

    # -- diagnostics --------------------------------------------------------
    def counts(self) -> dict:
        longs = [c for c in self.holders.values() if c.kind == "long"]
        return {
            "cap": self.cap,
            "used": len(self.holders),
            "free": self._free_count(),
            "short_held": sum(1 for c in self.holders.values() if c.kind == "short"),
            "long_base": sum(1 for c in longs if not c.loan),
            "long_loan": sum(1 for c in longs if c.loan),
        }
