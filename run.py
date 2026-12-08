#!/usr/bin/env python3
"""Convenience entry point for the proxy credit-policy replay.

Equivalent to ``python3 -m proxy_replay.cli run`` from the repository root.

Usage:
    python3 run.py                 # run matrix + sweeps, write reports/
    python3 run.py --print-md      # also print the Markdown report
    python3 run.py --no-sweep      # skip the parameter sweeps
    python3 -m unittest discover -s tests   # run the test suite
"""
import sys

from proxy_replay.cli import main

if __name__ == "__main__":
    # This wrapper is the convenient entry point: it always targets the
    # `run` subcommand, while still forwarding its flags.
    raise SystemExit(main(["run", *sys.argv[1:]]))
