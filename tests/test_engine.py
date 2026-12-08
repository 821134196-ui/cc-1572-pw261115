"""End-to-end replay tests: lock the three scenarios' measured metrics and
the segment-boundary / retransmit semantics."""
import unittest
from pathlib import Path
import tempfile

from proxy_replay.config import POLICY_BORROW, POLICY_FIXED, SimConfig
from proxy_replay.engine import run_scenario
from proxy_replay.report import run_and_write, segment_sweep, phase_sweep
from proxy_replay.scenarios import (
    burst_scenario,
    capdrop_scenario,
    interrupt_scenario,
)


def waits(result):
    return [s.wait_ms for s in result.shorts]


class BurstScenarioTests(unittest.TestCase):
    def test_fixed_reservation_gives_bounded_short_tail(self):
        r = run_scenario(burst_scenario(), POLICY_FIXED)
        self.assertEqual(waits(r),
                         [1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6])
        m = r.metrics
        self.assertEqual(m.short_wait_max_ms, 6)
        self.assertEqual(m.short_wait_mean_ms, 3.5)
        self.assertEqual(m.short_sla_breaches, 2)
        self.assertEqual(m.long_retransmit_bytes, 0)
        self.assertEqual(m.long_completed, 6)
        self.assertEqual(m.long_makespan_ms, 1024)

    def test_borrow_pays_boundary_reclaim_latency_but_finishes_longs_earlier(self):
        r = run_scenario(burst_scenario(), POLICY_BORROW)
        self.assertEqual(waits(r),
                         [3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8])
        m = r.metrics
        self.assertEqual(m.short_wait_max_ms, 8)
        self.assertEqual(m.short_sla_breaches, 6)
        self.assertEqual(m.long_retransmit_bytes, 0)
        self.assertEqual(m.long_makespan_ms, 518)  # reserved slots lent pre-burst

    def test_reclaim_happens_at_segment_boundary_not_mid_segment(self):
        r = run_scenario(burst_scenario(), POLICY_BORROW)
        releases = [e for e in r.timeline if e.kind == "boundary_release"]
        # Burst at t=50; loaned L004/L005 are mid segment 48->52 and return at 52.
        self.assertEqual([(e.t, e.detail.split()[0]) for e in releases],
                         [(52, "L004"), (52, "L005")])
        self.assertFalse(any(e.kind == "kill" for e in r.timeline))


class InterruptScenarioTests(unittest.TestCase):
    def test_hard_outage_retransmits_one_segment_per_active_long(self):
        rf = run_scenario(interrupt_scenario(), POLICY_FIXED)
        rb = run_scenario(interrupt_scenario(), POLICY_BORROW)
        # Fixed admits only the 4 long-partition streams at t=0.
        self.assertEqual(rf.metrics.long_retransmit_bytes, 4 * 64 * 1024)
        self.assertEqual(rf.metrics.long_retransmit_events, 4)
        self.assertTrue(all(e.reason == "outage_reset" and e.t == 201
                            for e in rf.retransmits))
        # Borrow fills all 6 slots via two reserved loans -> larger blast radius.
        self.assertEqual(rb.metrics.long_retransmit_bytes, 6 * 64 * 1024)
        self.assertEqual(rb.metrics.long_retransmit_events, 6)
        # Every flow resumes and delivers its full payload (no bytes lost).
        for r in (rf, rb):
            self.assertEqual(r.metrics.long_completed, 6)
            self.assertEqual(r.metrics.long_delivered_bytes, 6 * 8 * 1024 * 1024)
        # Post-recovery burst contends with reclaimed loans under borrow.
        self.assertEqual(rb.metrics.short_wait_max_ms, 8)
        self.assertEqual(rf.metrics.short_wait_max_ms, 4)


class CapDropScenarioTests(unittest.TestCase):
    def test_fixed_hard_evicts_excess_longs_mid_segment(self):
        r = run_scenario(capdrop_scenario(), POLICY_FIXED)
        self.assertEqual(r.metrics.long_retransmit_bytes, 3 * 64 * 1024)
        ev = r.retransmits
        self.assertEqual([(e.t, e.lid, e.reason) for e in ev],
                         [(123, "L001", "cap_evict"),
                          (123, "L002", "cap_evict"),
                          (123, "L003", "cap_evict")])
        self.assertEqual(r.metrics.long_completed, 6)  # evicted flows resume at 320

    def test_borrow_drains_at_boundaries_without_retransmit(self):
        r = run_scenario(capdrop_scenario(), POLICY_BORROW)
        self.assertEqual(r.metrics.long_retransmit_bytes, 0)
        self.assertEqual(r.metrics.long_retransmit_events, 0)
        self.assertEqual(r.metrics.long_completed, 6)
        kinds = [e.kind for e in r.timeline]
        self.assertIn("release_requested", kinds)
        self.assertIn("boundary_release", kinds)
        self.assertNotIn("kill", kinds)
        # Short tail stays small even though the shrink coincides with traffic.
        self.assertLessEqual(r.metrics.short_wait_max_ms, 5)


class SweepAndReportTests(unittest.TestCase):
    def test_segment_sweep_shows_boundary_penalty_growth(self):
        rows = segment_sweep()
        borrow_max = [r["short_max_wait_ms"] for r in rows if r["policy"] == POLICY_BORROW]
        fixed_max = [r["short_max_wait_ms"] for r in rows if r["policy"] == POLICY_FIXED]
        self.assertEqual(fixed_max, [6, 6, 6, 6, 6])  # partition always protects shorts
        self.assertEqual(borrow_max, [7, 8, 8, 12, 20])  # grows with segment duration
        self.assertGreaterEqual(borrow_max[-1], borrow_max[0])

    def test_phase_sweep_covers_boundary_residual_range(self):
        rows = phase_sweep()
        borrow = sorted(r["short_max_wait_ms"] for r in rows if r["policy"] == POLICY_BORROW)
        fixed = sorted(r["short_max_wait_ms"] for r in rows if r["policy"] == POLICY_FIXED)
        self.assertEqual(fixed, [6, 6, 6, 6])
        self.assertEqual(borrow, [7, 8, 9, 10])

    def test_report_writes_all_artifacts(self):
        with tempfile.TemporaryDirectory() as d:
            out = run_and_write(Path(d), do_sweep=True)
            for name in ("comparison.md", "results.json", "metrics.csv",
                         "sweep_segment.csv", "sweep_phase.csv"):
                self.assertTrue((Path(d) / name).exists(), name)
            self.assertIn("Borrow minus fixed", out["markdown"])

    def test_config_requires_divisible_segment(self):
        with self.assertRaises(ValueError):
            SimConfig(seg_bytes=65537, rate_b_per_ms=16 * 1024).seg_ticks


if __name__ == "__main__":
    unittest.main()
