"""Unit tests for the pure credit-control core."""
import unittest

from proxy_replay.config import POLICY_BORROW, POLICY_FIXED
from proxy_replay.credit import CreditBook


class FixedReservationTests(unittest.TestCase):
    def setUp(self):
        self.book = CreditBook(POLICY_FIXED, reserved_r=2)
        self.book.set_initial_cap(6)  # 4 long slots + 2 reserved short slots

    def test_long_partition_is_capped_but_reserved_slots_are_untouchable(self):
        for i in range(4):
            self.assertTrue(self.book.try_acquire_long(f"L{i}"))
        # Fifth long cannot touch the reserved partition.
        self.assertFalse(self.book.try_acquire_long("L4"))
        counts = self.book.counts()
        self.assertEqual(counts["long_base"], 4)
        self.assertEqual(counts["long_loan"], 0)
        # The two reserved slots still serve shorts immediately.
        self.assertTrue(self.book.try_acquire_short("S0"))
        self.assertTrue(self.book.try_acquire_short("S1"))
        self.assertFalse(self.book.try_acquire_short("S2"))

    def test_cap_shrink_evicts_excess_longs_immediately(self):
        for i in range(4):
            self.book.try_acquire_long(f"L{i}")
        decision = self.book.apply_cap(3)  # long quota = 3 - min(2,3) = 1
        self.assertEqual(decision.evict_now, ["L1", "L2", "L3"])
        self.assertEqual(decision.release_at_boundary, [])
        # Engine performs the eviction by releasing the permits.
        for lid in decision.evict_now:
            self.book.release(lid)
        self.assertEqual(self.book.counts()["used"], 1)

    def test_long_quota_clamps_to_zero_when_cap_below_reservation(self):
        book = CreditBook(POLICY_FIXED, reserved_r=2)
        book.set_initial_cap(2)  # cap == R: every slot is reserved for shorts
        self.assertFalse(book.try_acquire_long("L0"))
        self.assertTrue(book.try_acquire_short("S0"))
        self.assertTrue(book.try_acquire_short("S1"))


class BorrowingTests(unittest.TestCase):
    def setUp(self):
        self.book = CreditBook(POLICY_BORROW, reserved_r=2)
        self.book.set_initial_cap(6)

    def test_idle_reserved_slots_are_loaned_to_longs(self):
        for i in range(4):
            self.assertTrue(self.book.try_acquire_long(f"L{i}"))  # base partition
        self.assertTrue(self.book.try_acquire_long("L4"))       # loan #1
        self.assertTrue(self.book.try_acquire_long("L5"))       # loan #2
        self.assertFalse(self.book.try_acquire_long("L6"))       # pool full
        counts = self.book.counts()
        self.assertEqual((counts["long_base"], counts["long_loan"]), (4, 2))
        self.assertEqual(self.book.reclaim_loans(), ["L4", "L5"])

    def test_short_takes_any_free_permit_work_conservingly(self):
        self.assertTrue(self.book.try_acquire_long("L0"))
        self.assertTrue(self.book.try_acquire_short("S0"))
        self.assertEqual(self.book.counts()["used"], 2)

    def test_cap_shrink_requests_boundary_release_keeping_one_long(self):
        for i in range(6):
            self.book.try_acquire_long(f"L{i}")
        decision = self.book.apply_cap(3)
        # Keep the first long (L0 = the single non-reserved long slot under
        # cap 3 / R 2); every other long drains at a segment boundary.
        self.assertEqual(decision.evict_now, [])
        self.assertEqual(decision.release_at_boundary,
                         ["L1", "L2", "L3", "L4", "L5"])

    def test_reclaim_is_explicit_and_loans_remain_until_release(self):
        for i in range(6):
            self.book.try_acquire_long(f"L{i}")
        loans = self.book.reclaim_loans()
        self.assertEqual(loans, ["L4", "L5"])
        # Reclaim does not itself free permits; the engine releases at boundary.
        self.assertEqual(self.book.counts()["used"], 6)
        self.book.release("L4")
        self.book.release("L5")
        self.assertEqual(self.book.counts()["used"], 4)
        self.assertEqual(self.book.reclaim_loans(), [])

    def test_invalid_policy_rejected(self):
        with self.assertRaises(ValueError):
            CreditBook("nope", 1)


if __name__ == "__main__":
    unittest.main()
