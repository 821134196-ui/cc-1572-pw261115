# Local transport proxy — credit-policy replay comparison

Deterministic segment-level replay (tick=1 ms, segment=64 KiB, per-slot rate=16 KiB/ms → segment service 4 ms; short transfer=16 KiB → 1 ms; reserved short slots R=2; short SLA=5 ms).

Policies: **fixed** = static R-slot partition never lent to longs; **borrow** = reserved slots loaned to longs and reclaimed only at segment boundaries.

## Headline metrics

| scenario | policy | short n | tail max (ms) | p95 (ms) | mean (ms) | SLA breaches (> 5ms) | long retransmit (KiB) | retx events | long done | long makespan (ms) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| burst | fixed | 12 | 6.0 | 6.0 | 3.5 | 2 | 0.0 | 0 | 6/6 | 1024 |
| burst | borrow | 12 | 8.0 | 8.0 | 5.5 | 6 | 0.0 | 0 | 6/6 | 518 |
| interrupt | fixed | 12 | 4.0 | 4.0 | 2.167 | 0 | 256.0 | 4 | 6/6 | 1055 |
| interrupt | borrow | 12 | 8.0 | 8.0 | 6.167 | 8 | 384.0 | 6 | 6/6 | 551 |
| capdrop | fixed | 11 | 2.0 | 2.0 | 1.273 | 0 | 192.0 | 3 | 6/6 | 1224 |
| capdrop | borrow | 11 | 5.0 | 5.0 | 3.091 | 0 | 0.0 | 0 | 6/6 | 652 |

## Borrow minus fixed (the policy trade-off)

| scenario | Δ short tail max (ms) | Δ short mean (ms) | Δ SLA breaches | Δ retransmit (KiB) | Δ long makespan (ms) |
|---|---:|---:|---:|---:|---:|
| burst | +2 | +2.000 | +4 | +0.0 | -506 |
| interrupt | +4 | +4.000 | +8 | +128.0 | -504 |
| capdrop | +3 | +1.818 | +0 | -192.0 | -572 |

## Segment-size sweep — burst scenario (both policies)

| segment service (ms) | segment (KiB) | policy | short tail max (ms) | mean (ms) | SLA breaches | long makespan (ms) |
|---:|---:|---|---:|---:|---:|---:|
| 1 | 16 | fixed | 6.0 | 3.5 | 2 | 1024 |
| 1 | 16 | borrow | 7.0 | 4.5 | 4 | 518 |
| 2 | 32 | fixed | 6.0 | 3.5 | 2 | 1024 |
| 2 | 32 | borrow | 8.0 | 5.5 | 6 | 518 |
| 4 | 64 | fixed | 6.0 | 3.5 | 2 | 1024 |
| 4 | 64 | borrow | 8.0 | 5.5 | 6 | 518 |
| 8 | 128 | fixed | 6.0 | 3.5 | 2 | 1024 |
| 8 | 128 | borrow | 12.0 | 9.5 | 12 | 518 |
| 16 | 256 | fixed | 6.0 | 3.5 | 2 | 1024 |
| 16 | 256 | borrow | 20.0 | 17.5 | 12 | 518 |

## Phase sweep — burst arrival phase vs the 4 ms segment grid

| burst at (ms) | phase mod 4 | policy | short tail max (ms) | mean (ms) | SLA breaches |
|---:|---:|---|---:|---:|---:|
| 50 | 2 | fixed | 6.0 | 3.5 | 2 |
| 50 | 2 | borrow | 8.0 | 5.5 | 6 |
| 51 | 3 | fixed | 6.0 | 3.5 | 2 |
| 51 | 3 | borrow | 7.0 | 4.5 | 4 |
| 52 | 0 | fixed | 6.0 | 3.5 | 2 |
| 52 | 0 | borrow | 10.0 | 7.5 | 10 |
| 53 | 1 | fixed | 6.0 | 3.5 | 2 |
| 53 | 1 | borrow | 9.0 | 6.5 | 8 |

## Interpretation

**Burst (small-request burst).** Fixed reservation serves the burst from the 2 dedicated short slots with tail max 6 ms; borrow must reclaim the 2 loaned slots at segment boundaries, so the tail rises to 8 ms (extra wait is the residual of the in-flight segment, here 2 ms plus the 2-wide service queue). In return, borrow used the reserved slots for longs before the burst and cuts the long makespan 1024 -> 518 ms. Neither policy retransmits anything: all slot hand-backs happen at boundaries.

**Interrupt + resume.** A hard outage resets every *active* long connection mid-segment; each loses one uncommitted 64 KiB segment. Fixed has 4 active longs (partition cap) -> 256 KiB extra retransmit; borrow runs all 6 (two on loans) -> 384 KiB. Borrow also pays a reclaim tail on the post-recovery short burst (max 8 vs 4 ms) but resumes and finishes the long work much sooner (makespan 551 vs 1055 ms).

**Capacity reduction 6 -> 3.** This is the decisive contrast. Fixed enforces the partition immediately and hard-evicts 3 excess longs at t=123 mid-segment: 192 KiB retransmit and the evicted streams wait for the t=320 recovery (makespan 1224 ms). Borrow marks all excess longs for boundary return; they drain at t=124/125 with **zero** retransmit, and idle reserved slots are re-lent between short batches, so all longs finish by 652 ms. Short tail moves 2 -> 5 ms from the drain/reclaim phase but stays inside the SLA.

**Sweeps.** The segment-size sweep shows the borrow tail penalty scaling with segment service time (7 -> 20 ms as the segment grows 1 -> 16 ms) while fixed stays at 6 ms; the phase sweep shows the borrow tail ranging 7-10 ms purely from the burst's phase against the 4 ms segment grid. Operational knob: keep segments small enough that one boundary drain is within the short SLA, or add a bounded reclaim deadline / preemption for the fixed-like worst case.
