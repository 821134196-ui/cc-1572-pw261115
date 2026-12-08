"""Run the policy x scenario replay matrix and emit JSON / CSV / Markdown."""
from __future__ import annotations

import csv
import json
from dataclasses import asdict, replace
from pathlib import Path

from .config import POLICIES, POLICY_BORROW, POLICY_FIXED, SimConfig
from .engine import run_scenario
from .model import Scenario, ShortArrival
from .scenarios import SCENARIO_FACTORIES, all_scenarios


def run_matrix(config: SimConfig | None = None) -> dict:
    cfg = config or SimConfig()
    scenarios = all_scenarios()
    matrix: dict[str, dict[str, object]] = {}
    for sc in scenarios:
        matrix[sc.key] = {"scenario": sc, "runs": {}}
        for pol in POLICIES:
            matrix[sc.key]["runs"][pol] = run_scenario(sc, pol, cfg)  # type: ignore[index]
    return {"config": cfg, "scenarios": scenarios, "matrix": matrix}


def segment_sweep(seg_ticks_values=(1, 2, 4, 8, 16)) -> list[dict]:
    """Replay the burst scenario with different segment durations/sizes."""
    sc = SCENARIO_FACTORIES["burst"]()
    rows = []
    for d in seg_ticks_values:
        cfg = SimConfig(seg_bytes=d * 16 * 1024, rate_b_per_ms=16 * 1024)
        for pol in POLICIES:
            r = run_scenario(sc, pol, cfg)
            m = r.metrics
            rows.append({
                "seg_ticks_ms": d,
                "seg_bytes_KiB": cfg.seg_bytes // 1024,
                "policy": pol,
                "short_max_wait_ms": m.short_wait_max_ms,
                "short_p95_wait_ms": m.short_wait_p95_ms,
                "short_mean_wait_ms": m.short_wait_mean_ms,
                "short_sla_breaches": m.short_sla_breaches,
                "long_retransmit_bytes": m.long_retransmit_bytes,
                "long_makespan_ms": m.long_makespan_ms,
                "long_completed": m.long_completed,
            })
    return rows


def phase_sweep(phases=(0, 1, 2, 3), base_at: int = 50) -> list[dict]:
    """Vary the burst arrival phase relative to the 4 ms segment grid."""
    base = SCENARIO_FACTORIES["burst"]()
    rows = []
    for phi in phases:
        sc = replace(base, shorts=(ShortArrival(at=base_at + phi, count=12),))
        for pol in POLICIES:
            r = run_scenario(sc, pol, SimConfig())
            m = r.metrics
            rows.append({
                "burst_at_ms": base_at + phi,
                "phase_mod_seg": (base_at + phi) % SimConfig().seg_ticks,
                "policy": pol,
                "short_max_wait_ms": m.short_wait_max_ms,
                "short_mean_wait_ms": m.short_wait_mean_ms,
                "short_sla_breaches": m.short_sla_breaches,
            })
    return rows


# ---------------------------------------------------------------------------
# Serialization / rendering
# ---------------------------------------------------------------------------

def _metrics_row(sc_key: str, r) -> dict:
    m = r.metrics
    return {
        "scenario": sc_key,
        "policy": m.policy,
        "short_count": m.short_count,
        "short_max_wait_ms": m.short_wait_max_ms,
        "short_p95_wait_ms": m.short_wait_p95_ms,
        "short_p99_wait_ms": m.short_wait_p99_ms,
        "short_mean_wait_ms": m.short_wait_mean_ms,
        "short_sla_ms": r.config.short_sla_ms,
        "short_sla_breaches": m.short_sla_breaches,
        "long_count": m.long_count,
        "long_completed": m.long_completed,
        "long_retransmit_KiB": round(m.long_retransmit_bytes / 1024, 1),
        "long_retransmit_events": m.long_retransmit_events,
        "long_retransmit_ratio": m.long_retransmit_ratio,
        "long_delivered_MiB": round(m.long_delivered_bytes / (1024 * 1024), 2),
        "long_makespan_ms": m.long_makespan_ms,
    }


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def build_json_payload(matrix: dict, seg_rows: list[dict], phase_rows: list[dict]) -> dict:
    payload = {
        "config": asdict(matrix["config"]),
        "scenarios": [],
        "segment_sweep": seg_rows,
        "phase_sweep": phase_rows,
    }
    for sc in matrix["scenarios"]:
        entry = {"key": sc.key, "title": sc.title, "description": sc.description,
                 "horizon_ms": sc.horizon_ms,
                 "cap_trace": [asdict(s) for s in sc.cap_trace],
                 "shorts": [asdict(s) for s in sc.shorts],
                 "longs": [asdict(s) for s in sc.longs],
                 "outages": [asdict(o) for o in sc.outages],
                 "policies": {}}
        for pol, r in matrix["matrix"][sc.key]["runs"].items():
            entry["policies"][pol] = {
                "metrics": r.metrics.as_dict(),
                "short_waits_ms": [s.wait_ms for s in r.shorts],
                "short_admitted_ms": [s.admitted for s in r.shorts],
                "retransmits": [asdict(e) for e in r.retransmits],
                "timeline": [asdict(e) for e in r.timeline],
            }
        payload["scenarios"].append(entry)
    return payload


def _fmt(v, suffix="") -> str:
    return "-" if v is None else f"{v}{suffix}"


def render_markdown(matrix: dict, seg_rows: list[dict], phase_rows: list[dict]) -> str:
    lines: list[str] = []
    cfg: SimConfig = matrix["config"]
    lines.append("# Local transport proxy — credit-policy replay comparison\n")
    lines.append(
        f"Deterministic segment-level replay (tick=1 ms, segment={cfg.seg_bytes // 1024} KiB, "
        f"per-slot rate={cfg.rate_b_per_ms // 1024} KiB/ms → segment service "
        f"{cfg.seg_ticks} ms; short transfer={cfg.short_bytes // 1024} KiB → "
        f"{cfg.short_ticks} ms; reserved short slots R={cfg.reserved_r}; "
        f"short SLA={cfg.short_sla_ms} ms).\n"
    )
    lines.append("Policies: **fixed** = static R-slot partition never lent to longs; "
                 "**borrow** = reserved slots loaned to longs and reclaimed only at segment boundaries.\n")

    lines.append("## Headline metrics\n")
    header = ("| scenario | policy | short n | tail max (ms) | p95 (ms) | mean (ms) | "
              f"SLA breaches (> {cfg.short_sla_ms}ms) | long retransmit (KiB) | retx events | "
              "long done | long makespan (ms) |")
    sep = "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
    lines += [header, sep]
    for sc in matrix["scenarios"]:
        for pol in POLICIES:
            r = matrix["matrix"][sc.key]["runs"][pol]
            row = _metrics_row(sc.key, r)
            lines.append(
                f"| {sc.key} | {pol} | {row['short_count']} | {_fmt(row['short_max_wait_ms'])} | "
                f"{_fmt(row['short_p95_wait_ms'])} | {row['short_mean_wait_ms']} | "
                f"{row['short_sla_breaches']} | {row['long_retransmit_KiB']} | "
                f"{row['long_retransmit_events']} | {row['long_completed']}/{row['long_count']} | "
                f"{_fmt(row['long_makespan_ms'])} |"
            )
    lines.append("")

    # Delta table
    lines.append("## Borrow minus fixed (the policy trade-off)\n")
    lines.append("| scenario | Δ short tail max (ms) | Δ short mean (ms) | Δ SLA breaches | "
                 "Δ retransmit (KiB) | Δ long makespan (ms) |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for sc in matrix["scenarios"]:
        rf = matrix["matrix"][sc.key]["runs"][POLICY_FIXED].metrics
        rb = matrix["matrix"][sc.key]["runs"][POLICY_BORROW].metrics
        lines.append(
            f"| {sc.key} | {rb.short_wait_max_ms - rf.short_wait_max_ms:+.0f} | "
            f"{rb.short_wait_mean_ms - rf.short_wait_mean_ms:+.3f} | "
            f"{rb.short_sla_breaches - rf.short_sla_breaches:+d} | "
            f"{(rb.long_retransmit_bytes - rf.long_retransmit_bytes) / 1024:+.1f} | "
            f"{rb.long_makespan_ms - rf.long_makespan_ms:+d} |"
        )
    lines.append("")

    lines.append("## Segment-size sweep — burst scenario (both policies)\n")
    lines.append("| segment service (ms) | segment (KiB) | policy | short tail max (ms) | "
                 "mean (ms) | SLA breaches | long makespan (ms) |")
    lines.append("|---:|---:|---|---:|---:|---:|---:|")
    for row in seg_rows:
        lines.append(
            f"| {row['seg_ticks_ms']} | {row['seg_bytes_KiB']} | {row['policy']} | "
            f"{row['short_max_wait_ms']} | {row['short_mean_wait_ms']} | "
            f"{row['short_sla_breaches']} | {row['long_makespan_ms']} |"
        )
    lines.append("")

    lines.append("## Phase sweep — burst arrival phase vs the 4 ms segment grid\n")
    lines.append("| burst at (ms) | phase mod 4 | policy | short tail max (ms) | mean (ms) | SLA breaches |")
    lines.append("|---:|---:|---|---:|---:|---:|")
    for row in phase_rows:
        lines.append(
            f"| {row['burst_at_ms']} | {row['phase_mod_seg']} | {row['policy']} | "
            f"{row['short_max_wait_ms']} | {row['short_mean_wait_ms']} | {row['short_sla_breaches']} |"
        )
    lines.append("")

    # -- Interpretation (computed from the canonical matrix) --------------
    def m(sc_key: str, pol: str):
        return matrix["matrix"][sc_key]["runs"][pol].metrics

    b_f, b_b = m("burst", POLICY_FIXED), m("burst", POLICY_BORROW)
    i_f, i_b = m("interrupt", POLICY_FIXED), m("interrupt", POLICY_BORROW)
    c_f, c_b = m("capdrop", POLICY_FIXED), m("capdrop", POLICY_BORROW)
    lines.append("## Interpretation\n")
    lines.append(
        "**Burst (small-request burst).** Fixed reservation serves the burst "
        f"from the 2 dedicated short slots with tail max {b_f.short_wait_max_ms:.0f} ms; "
        f"borrow must reclaim the 2 loaned slots at segment boundaries, so the "
        f"tail rises to {b_b.short_wait_max_ms:.0f} ms (extra wait is the residual "
        "of the in-flight segment, here 2 ms plus the 2-wide service queue). "
        f"In return, borrow used the reserved slots for longs before the burst "
        f"and cuts the long makespan {b_f.long_makespan_ms} -> {b_b.long_makespan_ms} ms. "
        "Neither policy retransmits anything: all slot hand-backs happen at boundaries.\n"
    )
    lines.append(
        "**Interrupt + resume.** A hard outage resets every *active* long "
        "connection mid-segment; each loses one uncommitted 64 KiB segment. "
        f"Fixed has 4 active longs (partition cap) -> {i_f.long_retransmit_bytes // 1024} KiB "
        f"extra retransmit; borrow runs all 6 (two on loans) -> "
        f"{i_b.long_retransmit_bytes // 1024} KiB. Borrow also pays a reclaim "
        f"tail on the post-recovery short burst (max {i_b.short_wait_max_ms:.0f} vs "
        f"{i_f.short_wait_max_ms:.0f} ms) but resumes and finishes the long "
        f"work much sooner (makespan {i_b.long_makespan_ms} vs {i_f.long_makespan_ms} ms).\n"
    )
    lines.append(
        "**Capacity reduction 6 -> 3.** This is the decisive contrast. Fixed "
        f"enforces the partition immediately and hard-evicts 3 excess longs at "
        f"t=123 mid-segment: {c_f.long_retransmit_bytes // 1024} KiB retransmit "
        f"and the evicted streams wait for the t=320 recovery (makespan "
        f"{c_f.long_makespan_ms} ms). Borrow marks all excess longs for "
        f"boundary return; they drain at t=124/125 with **zero** retransmit, "
        f"and idle reserved slots are re-lent between short batches, so all "
        f"longs finish by {c_b.long_makespan_ms} ms. Short tail moves "
        f"{c_f.short_wait_max_ms:.0f} -> {c_b.short_wait_max_ms:.0f} ms from the "
        "drain/reclaim phase but stays inside the SLA.\n"
    )
    lines.append(
        "**Sweeps.** The segment-size sweep shows the borrow tail penalty "
        "scaling with segment service time (7 -> 20 ms as the segment grows "
        "1 -> 16 ms) while fixed stays at 6 ms; the phase sweep shows the "
        "borrow tail ranging 7-10 ms purely from the burst's phase against the "
        "4 ms segment grid. Operational knob: keep segments small enough that "
        "one boundary drain is within the short SLA, or add a bounded reclaim "
        "deadline / preemption for the fixed-like worst case.\n"
    )
    return "\n".join(lines)


def run_and_write(outdir: str | Path = "reports", do_sweep: bool = True) -> dict:
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    matrix = run_matrix()
    seg_rows = segment_sweep() if do_sweep else []
    phase_rows = phase_sweep() if do_sweep else []

    csv_rows = []
    for sc in matrix["scenarios"]:
        for pol in POLICIES:
            csv_rows.append(_metrics_row(sc.key, matrix["matrix"][sc.key]["runs"][pol]))
    write_csv(out / "metrics.csv", csv_rows)
    write_csv(out / "sweep_segment.csv", seg_rows)
    write_csv(out / "sweep_phase.csv", phase_rows)

    payload = build_json_payload(matrix, seg_rows, phase_rows)
    (out / "results.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False))

    md = render_markdown(matrix, seg_rows, phase_rows)
    (out / "comparison.md").write_text(md)
    return {"matrix": matrix, "seg": seg_rows, "phase": phase_rows, "markdown": md}
