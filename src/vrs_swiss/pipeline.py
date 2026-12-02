"""
One command from VRS points to qualification chances:

    1. checks the input files (same team names everywhere, valid round 1)
    2. runs the Monte Carlo (100,000 simulations)  -> output/montecarlo_results.csv, montecarlo_runs.csv

Inputs (data/):
    vrs_points.csv   team,points
    round1.csv       team1,team2   (in seed order: 1v9, 2v10, ...)

Usage (from the project root):
    vrs-swiss
    vrs-swiss --seed 1                         # repeatable
    vrs-swiss --bo3 all                        # every match best-of-three (e.g. a Stage 3)
(`python -m vrs_swiss` does the same as `vrs-swiss`.)
"""

from __future__ import annotations

import argparse
import os

from .montecarlo import run as run_montecarlo
from .swiss import add_calibration_args, calibration_from_args, load_pairs, load_points


def check_inputs(points_csv: str, round1_csv: str) -> None:
    """Stop early with a clear message instead of failing halfway through."""
    problems = []
    for f in (points_csv, round1_csv):
        if not os.path.exists(f):
            problems.append(f"missing file: {f}")
    if problems:
        raise SystemExit("\n".join(problems))

    points = load_points(points_csv)
    teams = set(points)
    if len(points) % 2:
        problems.append(f"{os.path.basename(points_csv)} has an odd number of teams ({len(points)})")

    round1 = load_pairs(round1_csv)
    used = [t for pair in round1 for t in pair]
    for t in sorted(set(used) - teams):
        problems.append(f"round1.csv: '{t}' is not in vrs_points.csv (check the spelling)")
    for t in sorted(teams - set(used)):
        problems.append(f"round1.csv: '{t}' has no round-1 match")
    for t in sorted({t for t in used if used.count(t) > 1}):
        problems.append(f"round1.csv: '{t}' plays more than once")

    if problems:
        raise SystemExit("Input problems:\n  " + "\n  ".join(problems))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="vrs-swiss",
                                 description="Simulate the Swiss stage: each team's chance to qualify.")
    ap.add_argument("-n", "--sims", type=int, default=100000, help="Simulations (default 100000)")
    ap.add_argument("--seed", type=int, default=None, help="Random seed, for repeatable results")
    ap.add_argument("--quiet", action="store_true", help="Don't print the Monte Carlo table")
    add_calibration_args(ap)
    ap.add_argument("--data-dir", default="data", help="Folder with the input CSVs (default: data)")
    ap.add_argument("--output-dir", default="output", help="Folder for generated CSVs (default: output)")
    args = ap.parse_args(argv)
    calibration = calibration_from_args(ap, args)

    points_csv = os.path.join(args.data_dir, "vrs_points.csv")
    round1_csv = os.path.join(args.data_dir, "round1.csv")
    check_inputs(points_csv, round1_csv)
    os.makedirs(args.output_dir, exist_ok=True)

    run_montecarlo(points_csv, round1_csv, args.sims, args.seed,
                   results_csv=os.path.join(args.output_dir, "montecarlo_results.csv"),
                   runs_csv=os.path.join(args.output_dir, "montecarlo_runs.csv"),
                   show_table=not args.quiet, calibration=calibration)


if __name__ == "__main__":
    main()
