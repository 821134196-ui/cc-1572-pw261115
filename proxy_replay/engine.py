"""Deterministic discrete-event replay engine for the proxy credit plane.

Time is integer milliseconds. Every long transfer is split into fixed-size
segments; a segment is committed (checkpoint advances) only when its
``SEG_TICKS`` service finishes at a segment boundary. A long that is killed
outside a boundary (immediate cap eviction or a hard outage reset) loses the
whole in-flight segment and re-sends it after resume -> extra retransmitted
bytes. A long asked to release under the borrow policy finishes its current
segment first, so no segment is lost.
"""
from __future__ import annotations

import heapq
from typing import Optional

from .config import POLICY_BORROW, SimConfig
from .credit import CreditBook
from .model import (
    LongRecord,
    Metrics,
    RetransmitEvent,
    RunResult,
    Scenario,
    ShortRecord,
    TimelineEvent,
)

# event ranks at the same timestamp: state changes, then completions, then arrivals
RANK_STATE = 0
RANK_DONE = 1
RANK_ARRIVE = 2


class Simulator:
    def __init__(self, scenario: Scenario, policy: str, config: Optional[SimConfig] = None):
        self.sc = scenario
        self.policy = policy
        self.cfg = config or SimConfig()
        self.book = CreditBook(policy, self.cfg.reserved_r)
        self.book.set_initial_cap(scenario.cap_trace[0].cap)

        self.shorts: dict[str, ShortRecord] = {}
        self.longs: dict[str, LongRecord] = {}
        self.short_order: list[str] = []
        self.long_order: list[str] = []
        self.short_q: list[str] = []
        self.long_q: list[str] = []

        self.retransmits: list[RetransmitEvent] = []
        self.timeline: list[TimelineEvent] = []

        self._heap: list[tuple] = []
        self._seq = 0
        self.now = 0
        self.long_blocked_until = -1
        self._short_size: dict[str, int] = {}

        self._schedule_trace()

    # ------------------------------------------------------------------ setup
    def _schedule(self, t: int, rank: int, kind: str, data: str = "") -> None:
        self._seq += 1
        heapq.heappush(self._heap, (t, self._seq, rank, kind, data))

    def _schedule_trace(self) -> None:
        sc = self.sc
        for step in sc.cap_trace[1:]:
            self._schedule(step.at, RANK_STATE, "CAP", str(step.cap))
        for spec in sc.shorts:
            for i in range(spec.count):
                sid = f"S{len(self.short_order):03d}"
                size = spec.size_bytes or self.cfg.short_bytes
                rec = ShortRecord(sid=sid, arrival=spec.at)
                self.shorts[sid] = rec
                self.short_order.append(sid)
                self._short_size[sid] = size
                self._schedule(spec.at, RANK_ARRIVE, "ARRIVE_SHORT", sid)
        for spec in sc.longs:
            for i in range(spec.count):
                lid = f"L{len(self.long_order):03d}"
                total = spec.bytes_total or sc.long_bytes
                rec = LongRecord(lid=lid, arrival=spec.at, bytes_total=total)
                self.longs[lid] = rec
                self.long_order.append(lid)
                self._schedule(spec.at, RANK_ARRIVE, "ARRIVE_LONG", lid)
        for out in sc.outages:
            self._schedule(out.at, RANK_STATE, "OUTAGE_START", str(out.resume))
            self._schedule(out.resume, RANK_STATE, "OUTAGE_END", "")

    _short_size: dict[str, int]

    # ------------------------------------------------------------------ run
    def run(self) -> RunResult:
        while self._heap:
            t = self._heap[0][0]
            if t > self.sc.horizon_ms:
                break
            # Batch every event at this timestamp and settle them in explicit
            # rank order (state changes -> boundary/completion events ->
            # arrivals); then run the scheduler once so same-instant arrivals
            # compete fairly for permits freed at this instant.
            batch = []
            while self._heap and self._heap[0][0] == t:
                batch.append(heapq.heappop(self._heap))
            batch.sort(key=lambda ev: (ev[2], ev[1]))  # (rank, seq)
            self.now = t
            for _t, _seq, _rank, kind, data in batch:
                self._dispatch(kind, data)
            self.pump()
        metrics = self._build_metrics()
        return RunResult(
            scenario=self.sc,
            policy=self.policy,
            config=self.cfg,
            metrics=metrics,
            shorts=[self.shorts[s] for s in self.short_order],
            longs=[self.longs[l] for l in self.long_order],
            retransmits=list(self.retransmits),
            timeline=list(self.timeline),
        )

    # ------------------------------------------------------------- dispatch
    def _dispatch(self, kind: str, data: str) -> None:
        if kind == "CAP":
            self._on_cap(int(data))
        elif kind == "OUTAGE_START":
            self._on_outage_start(int(data))
        elif kind == "OUTAGE_END":
            self.long_blocked_until = -1
            self._log(self.now, "outage_end", "long path recovered")
        elif kind == "ARRIVE_SHORT":
            self.short_q.append(data)
        elif kind == "ARRIVE_LONG":
            self.long_q.append(data)
        elif kind == "SHORT_DONE":
            self._on_short_done(data)
        elif kind == "SEG_DONE":
            self._on_seg_done(data)

    def _log(self, t: int, kind: str, detail: str) -> None:
        self.timeline.append(TimelineEvent(t=t, kind=kind, detail=detail))

    # ------------------------------------------------------------- events
    def _on_cap(self, new_cap: int) -> None:
        decision = self.book.apply_cap(new_cap)
        self._log(self.now, "cap", f"downstream cap -> {new_cap} (book={self.book.counts()})")
        if decision.evict_now:
            # Hard preemption: kill mid-segment and requeue for resume with
            # priority over never-admitted flows.
            self._kill_longs(decision.evict_now, "cap_evict")
        for lid in decision.release_at_boundary:
            rec = self.longs[lid]
            if rec.active and not rec.release_pending:
                rec.release_pending = True
                rec.release_reason = "cap_shrink"
                self._log(
                    self.now, "release_requested",
                    f"{lid} marked for boundary return (cap {self.book.cap})",
                )

    def _on_outage_start(self, resume_at: int) -> None:
        self.long_blocked_until = resume_at
        active = [lid for lid in self.long_order if self.longs[lid].active]
        self._log(self.now, "outage_start", f"hard interruption; {len(active)} long(s) reset")
        self._kill_longs(active, "outage_reset")

    def _on_short_done(self, sid: str) -> None:
        rec = self.shorts[sid]
        if rec.completed is not None:
            return
        rec.completed = self.now
        rec.wait_ms = self.now - rec.arrival
        self.book.release(sid)

    def _on_seg_done(self, lid: str) -> None:
        rec = self.longs[lid]
        if not rec.active or rec.segment_done_at != self.now:
            return  # stale event from a killed / re-scheduled segment
        # Segment boundary reached: the segment is committed / checkpointed.
        rec.checkpoint_bytes += self.cfg.seg_bytes
        rec.delivered_bytes = rec.checkpoint_bytes
        rec.phase_segments += 1
        rec.segment_done_at = None

        if rec.checkpoint_bytes >= rec.bytes_total:
            rec.active = False
            rec.completed_at = self.now
            self.book.release(lid)
            self._log(self.now, "long_complete",
                      f"{lid} done at {self.now}ms ({rec.bytes_total}B)")
            return

        if rec.release_pending:
            credit = self.book.release(lid)
            was_loan = credit.loan if credit else False
            rec.active = False
            rec.release_pending = False
            reason = rec.release_reason or "reclaim"
            rec.release_reason = None
            self._log(self.now, "boundary_release",
                      f"{lid} returned slot at segment boundary "
                      f"(reason={reason}, loan={was_loan}, checkpoint={rec.checkpoint_bytes}B)")
            self.long_q.append(lid)
            return

        self._start_segment(rec, self.now)

    def _start_segment(self, rec: LongRecord, t: int) -> None:
        rec.current_seg_started_at = t
        done = t + self.cfg.seg_ticks
        rec.segment_done_at = done
        self._schedule(done, RANK_DONE, "SEG_DONE", rec.lid)

    # ------------------------------------------------------- kill / retransmit
    def _kill_long(self, lid: str, reason: str) -> None:
        rec = self.longs[lid]
        if not rec.active:
            return
        # The segment currently in flight has not reached its boundary and is
        # uncommitted; resume re-sends the whole segment.
        rec.retransmit_bytes += self.cfg.seg_bytes
        rec.interruptions += 1
        self.retransmits.append(
            RetransmitEvent(t=self.now, lid=lid, reason=reason,
                            bytes_retransmitted=self.cfg.seg_bytes)
        )
        self.book.release(lid)
        rec.active = False
        rec.segment_done_at = None
        rec.release_pending = False
        rec.release_reason = None
        self._log(self.now, "kill",
                  f"{lid} killed mid-segment ({reason}); +{self.cfg.seg_bytes}B retransmit; "
                  f"checkpoint={rec.checkpoint_bytes}B")

    def _kill_longs(self, lids: list[str], reason: str) -> None:
        for lid in lids:
            self._kill_long(lid, reason)
        # Resume priority: requeue killed flows at the front in original order.
        for lid in reversed(lids):
            if lid in self.long_q:
                self.long_q.remove(lid)
            self.long_q.insert(0, lid)

    # ------------------------------------------------------------- scheduling
    def pump(self) -> None:
        # Shorts have strict priority.
        while self.short_q:
            sid = self.short_q[0]
            rec = self.shorts[sid]
            if rec.admitted is not None:
                self.short_q.pop(0)
                continue
            if self.book.try_acquire_short(sid):
                self.short_q.pop(0)
                rec.admitted = self.now
                credit = self.book.holders.get(sid)
                rec.slot_kind = "reserved" if not (credit and credit.loan) else "loan"
                ticks = self._short_ticks(sid)
                self._schedule(self.now + ticks, RANK_DONE, "SHORT_DONE", sid)
            else:
                if self.policy == POLICY_BORROW:
                    self._request_loan_reclaim()
                break  # no free permit; wait for a boundary release

        if self.short_q:
            return  # never let longs jump ahead of waiting shorts

        if self.now < self.long_blocked_until:
            return  # hard long-path outage; longs resume at OUTAGE_END

        while self.long_q:
            lid = self.long_q[0]
            rec = self.longs[lid]
            if rec.active:
                self.long_q.pop(0)
                continue
            if self.book.try_acquire_long(lid):
                self.long_q.pop(0)
                if rec.admitted_at is None:
                    rec.admitted_at = self.now
                rec.active = True
                credit = self.book.holders.get(lid)
                tag = "loan" if (credit and credit.loan) else "base"
                self._log(self.now, "long_admit",
                          f"{lid} admitted ({tag}); checkpoint={rec.checkpoint_bytes}B")
                self._start_segment(rec, self.now)
            else:
                break

    def _request_loan_reclaim(self) -> None:
        loans = self.book.reclaim_loans()
        for lid in loans:
            rec = self.longs.get(lid)
            if rec and rec.active and not rec.release_pending:
                rec.release_pending = True
                rec.release_reason = "short_reclaim"
                self._log(self.now, "reclaim_requested",
                          f"short waiting; reclaim borrowed slot from {lid} at next boundary")

    def _short_ticks(self, sid: str) -> int:
        size = self._short_size.get(sid, self.cfg.short_bytes)
        q, rem = divmod(size, self.cfg.rate_b_per_ms)
        if rem:  # pragma: no cover - config guarantees divisibility for defaults
            q += 1
        return max(1, q)

    # ------------------------------------------------------------- metrics
    def _build_metrics(self) -> Metrics:
        m = Metrics(policy=self.policy, scenario=self.sc.key)
        waits = [self.shorts[s].wait_ms for s in self.short_order
                 if self.shorts[s].wait_ms is not None]
        m.short_count = len(self.short_order)
        if waits:
            sw = sorted(waits)
            m.short_wait_max_ms = float(sw[-1])
            m.short_wait_p95_ms = float(_percentile(sw, 95))
            m.short_wait_p99_ms = float(_percentile(sw, 99))
            m.short_wait_mean_ms = round(sum(waits) / len(waits), 3)
            m.short_sla_breaches = sum(1 for w in waits if w > self.cfg.short_sla_ms)
        unfinished_s = [s for s in self.short_order if self.shorts[s].completed is None]
        if unfinished_s:
            m.notes.append(f"{len(unfinished_s)} short(s) not completed by horizon")

        m.long_count = len(self.long_order)
        m.long_completed = sum(1 for l in self.long_order
                               if self.longs[l].completed_at is not None)
        m.long_retransmit_bytes = sum(r.bytes_retransmitted for r in self.retransmits)
        m.long_retransmit_events = len(self.retransmits)
        m.long_payload_bytes = sum(self.longs[l].bytes_total for l in self.long_order)
        m.long_delivered_bytes = sum(self.longs[l].delivered_bytes for l in self.long_order)
        if m.long_payload_bytes:
            m.long_retransmit_ratio = round(
                m.long_retransmit_bytes / m.long_payload_bytes, 6
            )
        done_times = [self.longs[l].completed_at for l in self.long_order
                      if self.longs[l].completed_at is not None]
        if done_times:
            first_arrival = min(self.longs[l].arrival for l in self.long_order)
            m.long_makespan_ms = max(done_times) - first_arrival
        unfinished_l = [l for l in self.long_order
                        if self.longs[l].completed_at is None]
        if unfinished_l:
            m.notes.append(f"{len(unfinished_l)} long(s) not completed by horizon: {unfinished_l}")
        return m


def _percentile(sorted_values: list[int], pct: int) -> int:
    """Nearest-rank percentile on already-sorted values."""
    n = len(sorted_values)
    rank = -(-(pct * n) // 100)  # ceil(pct*n/100)
    rank = max(1, min(n, rank))
    return sorted_values[rank - 1]


def run_scenario(scenario: Scenario, policy: str,
                  config: Optional[SimConfig] = None) -> RunResult:
    return Simulator(scenario, policy, config).run()
