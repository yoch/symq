"""Regret of the bounded exact escalation against fixed engines (roadmap lot P1).

Strategies, each under the same 5 s budget per pair:

* ``p1``: ``symq.labs.escalation.verify_escalating`` with the frozen policy;
* ``p1_aa``: the same call again, the A/A arm of the 2026-11-30 protocol amendment;
* ``sat``: ``check_sat_equivalence`` alone;
* ``zdd_identity``: ``check_equivalence(backend="zdd-native")`` in the default identity order;
* ``zdd_auto``: the same with ``order="auto"``.

The two ZDD baselines also get a 4,000,000-node budget so that an exploding diagram stops
instead of exhausting memory, as in the M0 profile. Every decisive verdict is checked against
the frozen label. A censored trial counts as the full budget.

The regret of a strategy on a pair is its median time over the best median among ``p1``,
``sat``, ``zdd_identity`` and ``zdd_auto``. The predeclared rule, from the protocol
amendment, has two conditions. P1's maximum regret must be strictly below each baseline's. Its
median regret must be no higher than any baseline's.

The development partition is informative. The decision is a single run on the frozen holdout,
which needs ``--partition holdout --allow-holdout``.

    python -m benchmarks.escalation --output dev.json
    python -m benchmarks.escalation --partition holdout --allow-holdout --output holdout.json
    python -m benchmarks.escalation --report holdout.json
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from symq import Budget, ResourceLimitExceeded, check_equivalence
from symq.labs.escalation import FROZEN, verify_escalating
from symq.sat import Contract, check_sat_equivalence

try:  # ``python -m benchmarks.escalation``
    from . import perf_families
    from .environment import machine, receipt
    from .stage_profile import _cap_address_space, _peak_rss_kib
except ImportError:  # executed as a script
    import perf_families  # type: ignore[no-redef]
    from environment import machine, receipt  # type: ignore[no-redef]
    from stage_profile import _cap_address_space, _peak_rss_kib  # type: ignore[no-redef]

STRATEGIES = ("p1", "p1_aa", "sat", "zdd_identity", "zdd_auto")
BASELINES = ("sat", "zdd_identity", "zdd_auto")
BUDGET_SECONDS = 5.0
ZDD_BASELINE_NODES = 4_000_000


def _run(strategy: str, left, right, seconds: float) -> tuple[str, str | None]:
    """The verdict of one strategy and, for P1, the deciding stage."""
    if strategy in ("p1", "p1_aa"):
        result = verify_escalating(left, right, budget=Budget(max_seconds=seconds))
        return result.outcome, result.decided_by
    if strategy == "sat":
        return check_sat_equivalence(left, right, Contract(),
                                     Budget(max_seconds=seconds)).outcome, None
    order = None if strategy == "zdd_identity" else "auto"
    try:
        result = check_equivalence(left, right, backend="zdd-native", order=order,
                                   budget=Budget(max_seconds=seconds,
                                                 max_nodes=ZDD_BASELINE_NODES))
    except ResourceLimitExceeded:
        return "inconclusive", None
    return ("equivalent" if result.equivalent else "different"), None


def run(*, partition: str, repetitions: int, seconds: float, seed: int,
        only: tuple[str, ...] | None = None, progress: bool = True) -> dict:
    started_utc = datetime.now(UTC).isoformat(timespec="seconds")
    pairs = [p for p in perf_families.pairs(partition) if only is None or p.id in only]
    cells = {(p.id, s): {"id": p.id, "family": p.family, "expected": p.expected,
                         "strategy": s, "trials": []} for p in pairs for s in STRATEGIES}
    for pair in pairs:  # one untimed warm-up per cell
        for strategy in STRATEGIES:
            _run(strategy, pair.left, pair.right, seconds)
    rng = random.Random(seed)
    for repetition in range(repetitions):
        order = [(p, s) for p in pairs for s in STRATEGIES]
        rng.shuffle(order)
        for pair, strategy in order:
            began = time.perf_counter()
            outcome, stage = _run(strategy, pair.left, pair.right, seconds)
            elapsed = time.perf_counter() - began
            if outcome in ("equivalent", "different") and outcome != pair.expected:
                raise AssertionError(f"{pair.id} {strategy}: {outcome}, expected {pair.expected}")
            cells[pair.id, strategy]["trials"].append(
                {"repetition": repetition, "outcome": outcome, "seconds": elapsed,
                 "decided_by": stage})
        if progress:
            print(f"repetition {repetition + 1}/{repetitions} done", file=sys.stderr, flush=True)
    return {"name": "symq-escalation-v1",
            "configuration": {"partition": partition, "repetitions": repetitions,
                              "seconds": seconds, "seed": seed,
                              "only": None if only is None else sorted(only),
                              "policy": FROZEN.__dict__, "zdd_baseline_nodes": ZDD_BASELINE_NODES,
                              "warmup": 1},
            "started_utc": started_utc,
            "finished_utc": datetime.now(UTC).isoformat(timespec="seconds"),
            "environment": machine(), "receipt": receipt(), "peak_rss_kib": _peak_rss_kib(),
            "cells": list(cells.values())}


def _time(cell: dict, budget: float) -> float:
    """Median time, a censored trial counting as the full budget."""
    return statistics.median(t["seconds"] if t["outcome"] in ("equivalent", "different")
                             else max(t["seconds"], budget) for t in cell["trials"])


def regrets(record: dict) -> dict[str, dict[str, float]]:
    """Per strategy, per pair: median time over the best median of p1 and the baselines."""
    budget = record["configuration"]["seconds"]
    times = {(c["id"], c["strategy"]): _time(c, budget) for c in record["cells"]}
    identifiers = sorted({i for i, _ in times})
    result: dict[str, dict[str, float]] = {s: {} for s in STRATEGIES}
    for i in identifiers:
        best = min(times[i, s] for s in ("p1", *BASELINES))
        for s in STRATEGIES:
            result[s][i] = times[i, s] / best
    return result


def decision(record: dict) -> dict:
    r = regrets(record)
    summary = {s: {"max": max(r[s].values()), "median": statistics.median(r[s].values())}
               for s in STRATEGIES}
    adopt = all(summary["p1"]["max"] < summary[b]["max"]
                and summary["p1"]["median"] <= summary[b]["median"] for b in BASELINES)
    aa = [r["p1_aa"][i] / r["p1"][i] for i in r["p1"]]
    return {"strategies": summary, "aa_ratio_range": (min(aa), max(aa)), "adopt": adopt,
            "partition": record["configuration"]["partition"]}


def _fmt(value: float) -> str:
    return f"{value:.3f}"


def report(record: dict) -> str:
    d = decision(record)
    lines = [(f"Partition `{d['partition']}`; A/A ratio p1_aa/p1 per pair "
              f"{_fmt(d['aa_ratio_range'][0])}–{_fmt(d['aa_ratio_range'][1])}."), "",
             "| strategy | max regret | median regret |", "| --- | ---: | ---: |"]
    for strategy in STRATEGIES:
        row = d["strategies"][strategy]
        lines.append(f"| {strategy} | {_fmt(row['max'])} | {_fmt(row['median'])} |")
    lines += ["", (f"Rule (P1 max regret strictly below every baseline's, median no higher): "
                   f"{'met' if d['adopt'] else 'not met'}."), "",
              "| pair | " + " | ".join(f"{s} ms" for s in STRATEGIES) + " | P1 stage |",
              "| --- | " + " | ".join("---:" for _ in STRATEGIES) + " | --- |"]
    budget = record["configuration"]["seconds"]
    by = {(c["id"], c["strategy"]): c for c in record["cells"]}
    for identifier in sorted({i for i, _ in by}):
        stages = sorted({t["decided_by"] or "none" for t in by[identifier, "p1"]["trials"]})
        cells = []
        for strategy in STRATEGIES:
            cell = by[identifier, strategy]
            censored = sum(t["outcome"] not in ("equivalent", "different") for t in cell["trials"])
            text = f"{_time(cell, budget) * 1e3:.3g}"
            cells.append(text + (f" ({censored} censored)" if censored else ""))
        lines.append(f"| `{identifier}` | " + " | ".join(cells) + f" | {', '.join(stages)} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--partition", choices=perf_families.PARTITIONS, default="development")
    parser.add_argument("--allow-holdout", action="store_true")
    parser.add_argument("--repetitions", type=int, default=15)
    parser.add_argument("--seconds", type=float, default=BUDGET_SECONDS)
    parser.add_argument("--seed", type=int, default=2026113002)
    parser.add_argument("--only", nargs="+")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    if args.report is not None:
        print(report(json.loads(args.report.read_text("utf-8"))))
        return 0
    if args.partition == "holdout" and not args.allow_holdout:
        parser.error("the holdout is frozen: pass --allow-holdout only for the single "
                     "predeclared confirmatory run")
    if args.repetitions < 1 or args.seconds <= 0:
        parser.error("repetitions and seconds must be positive")
    _cap_address_space(6 << 30)
    record = run(partition=args.partition, repetitions=args.repetitions, seconds=args.seconds,
                 seed=args.seed, only=None if args.only is None else tuple(args.only))
    if args.output is not None:
        args.output.write_text(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n",
                               "utf-8")
    print(report(record))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
