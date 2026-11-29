"""
16-team Swiss stage (3 wins advance, 3 losses eliminated), paired as in Valve's Major
Supplemental Rulebook:

  Round 1: pairings are given, in seed order: row 1 is seed 1 vs seed 9, row 2 is
           seed 2 vs seed 10, ... row 8 is seed 8 vs seed 16. The rows set the seeds.
  Later rounds: teams play opponents with the same record. Within a record, teams are
  ranked by:
    1. Difficulty Score (Buchholz): the wins minus losses of every opponent faced so far
    2. Initial seed
  Rounds 2 and 3: the highest-ranked team plays the lowest-ranked team it hasn't played
           yet, then the next highest, and so on.
  Rounds 4 and 5 (groups of 6): the first row of Valve's priority table (PRIORITY_TABLE:
           1v6 2v5 3v4, then 1v6 2v4 3v5, ...) that has no rematch.
  Rematches happen only when no pairing avoids them.
  Records: round 2 has 1-0 and 0-1; round 3 has 2-0, 1-1 and 0-2; round 4 has 2-1 and
  1-2; round 5 has 2-2.

Results can be entered by hand (SwissStage.record_result) or simulated with VRS
win probabilities, updating ratings after every match (vrs_match.update_ratings).
Simulated win probabilities are calibrated (see vrs_match.calibrate): the raw VRS
model is overconfident, so each chance is shrunk towards 50%, by a slope that depends on
the series format:
  BO1 0.47, BO3 0.61 (defaults, from HLTV 1-star matches 2024-2026; 1 = raw model).
Which matches are best-of-three (--bo3):
  deciders  matches where a team can advance or be eliminated (2-0, 2-1, 2-2, 1-2, 0-2),
            the rest BO1, as in Major Stage 1 and 2 (default)
  all       every match BO3
  none      every match BO1
Every match is still one random draw; a BO3 match just uses the BO3 slope for the series.

Command line (simulates the whole stage):
    python -m vrs_swiss.swiss data/vrs_points.csv
    python -m vrs_swiss.swiss data/vrs_points.csv --round1 data/round1.csv --seed 7
round1.csv has two columns (team1,team2), one row per match, in seed order (see above).
Without it, the hard-coded ROUND1 matchups below are used.
"""

from __future__ import annotations

import argparse
import csv
import random
from dataclasses import dataclass, field

from .vrs_match import (CALIBRATION_BO1, CALIBRATION_BO3, calibrate, calibrated_win_probability,
                        update_ratings)

WINS_TO_ADVANCE = 3
LOSSES_TO_ELIMINATE = 3
BO3_RULES = ("deciders", "all", "none")

# Valve's pairing table for groups of 6 in rounds 4 and 5, by rank within the group.
# The first row without a rematch is used. The 15 rows are every possible pairing of 6 teams.
PRIORITY_TABLE = [
    ((1, 6), (2, 5), (3, 4)), ((1, 6), (2, 4), (3, 5)), ((1, 5), (2, 6), (3, 4)),
    ((1, 5), (2, 4), (3, 6)), ((1, 4), (2, 6), (3, 5)), ((1, 4), (2, 5), (3, 6)),
    ((1, 6), (2, 3), (4, 5)), ((1, 5), (2, 3), (4, 6)), ((1, 3), (2, 6), (4, 5)),
    ((1, 3), (2, 5), (4, 6)), ((1, 4), (2, 3), (5, 6)), ((1, 3), (2, 4), (5, 6)),
    ((1, 2), (3, 6), (4, 5)), ((1, 2), (3, 5), (4, 6)), ((1, 2), (3, 4), (5, 6)),
]


@dataclass(frozen=True)
class Calibration:
    """Calibration slope per series format, and which Swiss matches are best-of-three."""
    bo1: float = CALIBRATION_BO1
    bo3: float = CALIBRATION_BO3
    bo3_matches: str = "deciders"   # see BO3_RULES / the module docstring

    def __post_init__(self) -> None:
        for slope in (self.bo1, self.bo3):
            calibrate(0.5, slope)   # raises ValueError unless 0 <= slope <= 1
        if self.bo3_matches not in BO3_RULES:
            raise ValueError(f"bo3_matches must be one of {', '.join(BO3_RULES)}, got {self.bo3_matches!r}")

    @classmethod
    def single(cls, slope: float) -> "Calibration":
        """The same slope for every match (1 = raw VRS model)."""
        return cls(slope, slope)

    def best_of(self, wins: int, losses: int) -> int:
        """Series length for a match between two teams on this record."""
        if self.bo3_matches == "all":
            return 3
        if self.bo3_matches == "none":
            return 1
        decider = wins == WINS_TO_ADVANCE - 1 or losses == LOSSES_TO_ELIMINATE - 1
        return 3 if decider else 1

    def slope(self, best_of: int) -> float:
        return self.bo3 if best_of == 3 else self.bo1

    def describe(self) -> str:
        if self.bo1 == self.bo3:
            return "raw VRS model" if self.bo1 == 1 else f"calibration {self.bo1:g} for every match"
        rule = {"deciders": "BO3 = advancement/elimination matches", "all": "every match BO3",
                "none": "every match BO1"}[self.bo3_matches]
        return f"calibration BO1 {self.bo1:g}, BO3 {self.bo3:g} ({rule})"


@dataclass
class Team:
    name: str
    points: float
    wins: int = 0
    losses: int = 0
    opponents: set[str] = field(default_factory=set)
    seed: int = 0   # initial seed, set by the round-1 order

    @property
    def record(self) -> tuple[int, int]:
        return (self.wins, self.losses)

    @property
    def active(self) -> bool:
        return self.wins < WINS_TO_ADVANCE and self.losses < LOSSES_TO_ELIMINATE


@dataclass
class Match:
    round: int
    group: str
    team1: str
    team2: str
    winner: str | None = None
    best_of: int = 1


class SwissStage:
    def __init__(self, teams: dict[str, float], rng: random.Random | None = None,
                 update_points: bool = True, calibration: Calibration | float | None = None):
        self.teams = {name: Team(name, pts) for name, pts in teams.items()}
        self.rng = rng or random.Random()
        # True: VRS points change after every match (later win chances use them).
        # False: every match uses the points the teams started the stage with.
        self.update_points = update_points
        # Slopes used to shrink win probabilities towards 50%, per series format.
        # A plain number means the same slope for every match (1 = raw VRS model).
        if calibration is None:
            calibration = Calibration()
        elif not isinstance(calibration, Calibration):
            calibration = Calibration.single(calibration)
        self.calibration = calibration
        self.round = 0
        self.matches: list[Match] = []

    # ---- pairing -------------------------------------------------------------------
    def set_round1(self, pairs: list[tuple[str, str]]) -> list[Match]:
        """Round-1 matches in seed order: row i is seed i vs seed i + len(pairs) (Valve: 1v9 ... 8v16)."""
        if self.round != 0:
            raise ValueError("round 1 already set")
        used = [t for p in pairs for t in p]
        if sorted(used) != sorted(self.teams) :
            raise ValueError("round 1 must use every team exactly once")
        for i, (a, b) in enumerate(pairs):
            self.teams[a].seed = i + 1
            self.teams[b].seed = i + 1 + len(pairs)
        self.round = 1
        new = [Match(1, "0-0", a, b, best_of=self.calibration.best_of(0, 0)) for a, b in pairs]
        self.matches += new
        return new

    def difficulty(self, team: Team) -> int:
        """Difficulty Score (Buchholz): wins minus losses of every opponent faced so far."""
        return sum(self.teams[o].wins - self.teams[o].losses for o in team.opponents)

    def groups(self) -> dict[tuple[int, int], list[Team]]:
        """Active teams grouped by record, best record first; each group ranked by
        Difficulty Score (highest first), then initial seed."""
        g: dict[tuple[int, int], list[Team]] = {}
        for t in self.teams.values():
            if t.active:
                g.setdefault(t.record, []).append(t)
        for members in g.values():
            members.sort(key=lambda t: (-self.difficulty(t), t.seed))
        return dict(sorted(g.items(), key=lambda kv: (-kv[0][0], kv[0][1])))

    @staticmethod
    def _high_vs_low(ranked: list[Team], allow_rematch: bool = False) -> list[tuple[Team, Team]] | None:
        """Highest-ranked team vs the lowest-ranked team it hasn't played, and so on down.
        Backtracks if that leaves the remaining teams with only rematches."""
        if not ranked:
            return []
        top, rest = ranked[0], ranked[1:]
        for opp in reversed(rest):
            if allow_rematch or opp.name not in top.opponents:
                sub = SwissStage._high_vs_low([t for t in rest if t is not opp], allow_rematch)
                if sub is not None:
                    return [(top, opp)] + sub
        return None

    @staticmethod
    def _priority_table(ranked: list[Team]) -> list[tuple[Team, Team]] | None:
        """First row of Valve's table for a group of 6 that has no rematch."""
        for row in PRIORITY_TABLE:
            pairs = [(ranked[i - 1], ranked[j - 1]) for i, j in row]
            if all(b.name not in a.opponents for a, b in pairs):
                return pairs
        return None

    def pair_next_round(self) -> list[Match]:
        if self.round == 0:
            raise ValueError("set round 1 first (set_round1)")
        if any(m.winner is None for m in self.matches):
            raise ValueError("record all results of the current round first")
        groups = self.groups()
        if not groups:
            return []
        self.round += 1
        new: list[Match] = []
        for (w, l), ranked in groups.items():
            if len(ranked) % 2:
                raise ValueError(f"odd number of teams at {w}-{l}")
            pairs = None
            if self.round >= 4 and len(ranked) == 6:
                pairs = self._priority_table(ranked)
            if pairs is None:
                pairs = self._high_vs_low(ranked)
            if pairs is None:   # every pairing has a rematch: allowed as a last resort
                pairs = self._high_vs_low(ranked, allow_rematch=True)
            best_of = self.calibration.best_of(w, l)
            new += [Match(self.round, f"{w}-{l}", a.name, b.name, best_of=best_of) for a, b in pairs]
        self.matches += new
        return new

    # ---- results -------------------------------------------------------------------
    def record_result(self, match: Match, winner: str) -> None:
        if winner not in (match.team1, match.team2):
            raise ValueError(f"{winner} did not play in {match.team1} vs {match.team2}")
        loser = match.team2 if winner == match.team1 else match.team1
        w, l = self.teams[winner], self.teams[loser]
        match.winner = winner
        w.wins += 1
        l.losses += 1
        w.opponents.add(loser)
        l.opponents.add(winner)
        if self.update_points:
            w.points, l.points = update_ratings(w.points, l.points)

    def simulate_result(self, match: Match) -> float:
        """Pick a winner using the calibrated VRS win probability; returns team1's win chance.
        The calibration slope depends on the match format (match.best_of)."""
        p1 = calibrated_win_probability(self.teams[match.team1].points,
                                        self.teams[match.team2].points,
                                        self.calibration.slope(match.best_of))
        self.record_result(match, match.team1 if self.rng.random() < p1 else match.team2)
        return p1

    def simulate_to_end(self) -> None:
        """Simulate every remaining match (round 1 must already be set)."""
        while True:
            for m in self.matches:
                if m.winner is None:
                    self.simulate_result(m)
            if not self.pair_next_round():
                return

    @property
    def finished(self) -> bool:
        return self.round > 0 and not self.groups() and all(m.winner for m in self.matches)


# ---- CLI ---------------------------------------------------------------------------
def add_calibration_args(p: argparse.ArgumentParser) -> None:
    """The calibration options shared by every command."""
    p.add_argument("--calibration-bo1", type=float, default=CALIBRATION_BO1,
                   help=f"Shrink BO1 win chances towards 50%% (default {CALIBRATION_BO1}; 1 = raw VRS model)")
    p.add_argument("--calibration-bo3", type=float, default=CALIBRATION_BO3,
                   help=f"Shrink BO3 win chances towards 50%% (default {CALIBRATION_BO3}; 1 = raw VRS model)")
    p.add_argument("--calibration", type=float, default=None,
                   help="One slope for every match, overriding the two above "
                        "(e.g. 0.8 = Valve's evaluation, 1 = raw VRS model)")
    p.add_argument("--bo3", choices=BO3_RULES, default="deciders",
                   help="Which matches are best-of-three: deciders = advancement and elimination "
                        "matches, the rest BO1 (default, as in Major Stage 1 and 2); all; none")


def calibration_from_args(p: argparse.ArgumentParser, args: argparse.Namespace) -> Calibration:
    if args.calibration is not None:
        bo1 = bo3 = args.calibration
    else:
        bo1, bo3 = args.calibration_bo1, args.calibration_bo3
    try:
        return Calibration(bo1, bo3, args.bo3)
    except ValueError as e:
        p.error(str(e))


def load_points(path: str) -> dict[str, float]:
    with open(path, newline="") as f:
        return {row["team"]: float(row["points"]) for row in csv.DictReader(f)}


def load_pairs(path: str) -> list[tuple[str, str]]:
    with open(path, newline="") as f:
        rows = [r for r in csv.reader(f) if r]
    if rows and rows[0][0].lower() == "team1":
        rows = rows[1:]
    return [(a.strip(), b.strip()) for a, b, *_ in rows]


# Fixed round-1 matchups, in seed order (row 1 = seed 1 vs seed 9). These do NOT change
# if VRS points change. PGL Major Singapore 2026 Stage 2.
ROUND1 = [
    ("FUT Esports", "FlyQuest"),
    ("Nemiga Gaming", "Ninjas in Pyjamas"),
    ("G2 Esports", "Team Liquid"),
    ("1win", "Eternal Fire"),
    ("Natus Vincere", "PVISION"),
    ("Astralis", "Imperial Esports"),
    ("The MongolZ", "Lynn Vision Gaming"),
    ("MIBR", "100 Thieves"),
]


def main() -> None:
    p = argparse.ArgumentParser(description="Simulate a Swiss stage using VRS points.")
    p.add_argument("points_csv")
    p.add_argument("--round1", help="CSV of round-1 pairings (team1,team2)")
    p.add_argument("--seed", type=int, default=None, help="Random seed for draws/results")
    add_calibration_args(p)
    args = p.parse_args()

    points = load_points(args.points_csv)
    stage = SwissStage(points, random.Random(args.seed), calibration=calibration_from_args(p, args))
    stage.set_round1(load_pairs(args.round1) if args.round1 else ROUND1)
    print(f"Win chances: {stage.calibration.describe()}")

    while True:
        current = [m for m in stage.matches if m.round == stage.round]
        print(f"\n### Round {stage.round}\n")
        print("| Group | Format | Match | Win % (team 1) | Winner |")
        print("|---|---|---|---|---|")
        for m in current:
            p1 = stage.simulate_result(m)
            print(f"| {m.group} | BO{m.best_of} | {m.team1} vs {m.team2} | {p1 * 100:.0f}% | {m.winner} |")
        if not stage.pair_next_round():
            break

    print("\n### Final standings\n")
    print("| Team | Record | Result | VRS before | VRS after |")
    print("|---|---|---|---|---|")
    for t in sorted(stage.teams.values(), key=lambda t: (-t.wins, t.losses, -t.points)):
        res = "Advanced" if t.wins == WINS_TO_ADVANCE else "Eliminated"
        print(f"| {t.name} | {t.wins}-{t.losses} | {res} | {points[t.name]:.0f} | {t.points:.0f} |")


if __name__ == "__main__":
    main()
