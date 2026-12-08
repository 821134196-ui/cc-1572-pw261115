"""Command line entry: ``python3 -m proxy_replay.cli run``."""
from __future__ import annotations

import argparse
import sys

from .report import run_and_write


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="proxy_replay",
        description="Replay the local transport proxy credit-policy scenarios.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="run all scenarios x policies and write reports")
    p_run.add_argument("--outdir", default="reports", help="output directory (default: reports)")
    p_run.add_argument("--no-sweep", action="store_true", help="skip segment/phase sweeps")
    p_run.add_argument("--print-md", action="store_true",
                       help="print the Markdown comparison to stdout as well")

    args = parser.parse_args(argv)
    if args.cmd == "run":
        result = run_and_write(args.outdir, do_sweep=not args.no_sweep)
        md = result["markdown"]
        # Print a compact console table.
        for line in md.splitlines():
            if line.startswith("| ") and ("scenario" in line or "burst" in line
                                          or "interrupt" in line or "capdrop" in line):
                print(line)
        print(f"\nWrote reports to {args.outdir}/: comparison.md, results.json, "
              f"metrics.csv" + ("" if args.no_sweep else ", sweep_segment.csv, sweep_phase.csv"))
        if args.print_md:
            print("\n" + md)
        return 0
    parser.error(f"unknown command {args.cmd!r}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
