"""Paired, interleaved measurement of SAT solvers inside the killable worker (plan lot S3).

    python -m benchmarks.isolated_solvers --output isolated-solvers.json      # 15 repetitions
    python -m benchmarks.isolated_solvers --repetitions 1 --output smoke.json  # smoke run
    python -m benchmarks.isolated_solvers --report isolated-solvers.json
    python -m benchmarks.isolated_solvers --list

Cells: the eight solve-dominated development cells frozen by the protocol amendment of
30 November 2026 (``docs/plans/2026-11-29-performance-roadmap.md``): the SAT cells of class
``search`` whose staged median is at least 50 ms in the M0 record. Family pairs come from
``benchmarks.perf_families.pairs("development")`` (digest-checked), the two KMB cases from
``benchmarks.stage_profile._cases("comparative", "development")``. No holdout pair is read.

Arms, all with the default full-output contract and the same per-trial budget (5 s):

* ``inprocess_glucose`` -- ``symq.sat.check_sat_equivalence`` (the baseline);
* ``inprocess_glucose_aa`` -- the same call under another name (the A/A arm of the amendment);
* ``isolated_glucose`` -- ``symq.labs.isolated_decide.decide_isolated(solver="glucose4")``;
* ``isolated_cadical`` -- the same with ``solver="cadical195"``.

An isolated trial includes everything the caller pays: CNF export, worker start-up (interpreter
and ``pysat`` import), clause parsing and loading in the child, the search, transport and witness
replay. Its parent-side stages and the solve time the child reports are recorded, so the
conversion overhead is visible. Every repetition shuffles the cells, and the arms of each cell,
with one seeded generator, after one untimed warm-up trial per cell and arm.

Censoring: a trial without a verdict enters the ratios at the budget, whatever stopped it (the
convention the amendment fixes for P1; it is silent for S3). Censored trials are counted per cell
and arm. A decided verdict that differs from the pair's expected outcome aborts the run.

``decision(record)`` applies the amended rule: per cell, the median over repetitions of the paired
ratio of an arm to ``inprocess_glucose``; the rule is met when the median over the eight cells of
``isolated_cadical``'s ratio is at most 0.80 and no cell is slower, a cell counting as slower only
if its ratio exceeds both 1.10 and the worst A/A cell ratio of the same run. ``isolated_glucose``
is reported for information: the same solver behind the same isolation, though on the exported
CNF, whose normalized clause list can send Glucose down another search than the in-process
encoder's list. The reading is a decision only for a
complete run: all eight cells and at least 15 repetitions. Memory: the process-wide peak RSS of
the harness and of its largest reaped child (``ru_maxrss``), not a per-trial figure.

Nothing here is a performance claim: a claim needs the full run on a quiet machine, read against
the predeclared rule, and the maintainer's decision.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from symq import Budget
from symq.labs.isolated_decide import decide_isolated
from symq.sat import Contract, check_sat_equivalence

try:  # ``python -m benchmarks.isolated_solvers``
    from . import perf_families, stage_profile
    from .environment import machine, receipt
except ImportError:  # executed as a script
    import perf_families  # type: ignore[no-redef]
    import stage_profile  # type: ignore[no-redef]
    from environment import machine, receipt  # type: ignore[no-redef]

SCHEMA_VERSION = 1
KIND = "symq_isolated_solvers_bench"
DEFAULT_REPETITIONS = 15
DEFAULT_SEED = 2026113003
DEFAULT_BUDGET = 5.0
WORKER_MEMORY_BYTES = 1 << 30
HARNESS_ADDRESS_SPACE = 6 << 30
CELLS = (
    "gf2n-impl-n6-equiv",
    "gf2n-impl-n6-rare",
    "random-variant-gates120-seed32-width20-equiv",
    "random-variant-gates120-seed32-width20-rare",
    "random-variant-gates200-seed33-width32-equiv",
    "random-variant-gates200-seed33-width32-rare",
    "kmb-gf16-original-vs-tower",
    "kmb-gf64-original-vs-tower",
)
"""The eight solve-dominated cells of the 2026-11-30 protocol amendment, frozen before timing."""
BASELINE = "inprocess_glucose"
AA = "inprocess_glucose_aa"
DECIDING = "isolated_cadical"
ARMS = (BASELINE, AA, "isolated_glucose", DECIDING)
DECIDED = ("equivalent", "different")
MEDIAN_RULE = 0.80
SLOWER_FLOOR = 1.10
MIN_REPETITIONS = 15


def cases(selected: tuple[str, ...] = CELLS) -> list[dict]:
    """The selected frozen cells as ``{id, family, expected, left, right}``, in ``CELLS`` order."""
    unknown = sorted(set(selected) - set(CELLS))
    if unknown:
        raise ValueError(f"not a frozen S3 cell: {', '.join(unknown)}")
    found = {pair.id: {"id": pair.id, "family": pair.family, "expected": pair.expected,
                       "left": pair.left, "right": pair.right}
             for pair in perf_families.pairs("development") if pair.id in selected}
    if any(identifier.startswith("kmb-") for identifier in selected):
        for case in stage_profile._cases("comparative", "development"):
            if case["id"] in selected:
                found[case["id"]] = case
    missing = sorted(set(selected) - set(found))
    if missing:
        raise ValueError(f"frozen cells not found in the development material: {missing}")
    return [found[identifier] for identifier in CELLS if identifier in selected]


def _inprocess(case: dict, budget: float) -> dict:
    verdict = check_sat_equivalence(case["left"], case["right"], Contract(),
                                    Budget(max_seconds=budget))
    return {"outcome": verdict.outcome, "detail": verdict.detail, "solver": verdict.solver,
            "variables": verdict.variables, "clauses": verdict.clauses,
            "verdict_seconds": verdict.seconds}


def _isolated(solver: str) -> Callable[[dict, float], dict]:
    def call(case: dict, budget: float) -> dict:
        result = decide_isolated(case["left"], case["right"], Contract(), solver=solver,
                                 wall_seconds=budget, memory_bytes=WORKER_MEMORY_BYTES)
        return {"outcome": result.outcome, "detail": result.detail, "reason": result.reason,
                "solver": result.solver, "proof_status": result.proof_status,
                "variables": result.variables, "clauses": result.clauses,
                "verdict_seconds": result.seconds, "stages": result.stages,
                "worker_solve_seconds": result.worker_solve_seconds}
    return call


RUNNERS: dict[str, Callable[[dict, float], dict]] = {
    BASELINE: _inprocess,
    AA: _inprocess,
    "isolated_glucose": _isolated("glucose4"),
    DECIDING: _isolated("cadical195"),
}


def _trial(arm: str, case: dict, budget: float) -> dict:
    started = time.perf_counter()
    sample = RUNNERS[arm](case, budget)
    sample["seconds"] = time.perf_counter() - started
    if sample["outcome"] in DECIDED and sample["outcome"] != case["expected"]:
        raise SystemExit(f"wrong verdict: {case['id']} {arm} gave {sample['outcome']}, "
                         f"{case['expected']} expected")
    return sample


def _peak_rss_kib() -> dict:
    try:
        import resource
    except ImportError:  # not POSIX
        return {"self": None, "children": None}
    return {"self": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
            "children": int(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)}


def run(selected: list[dict], *, repetitions: int, seed: int, budget: float, warmup: int = 1,
        progress: bool = False) -> dict:
    """Measure every arm on every selected cell; the record ``decision`` and ``report`` read."""
    if repetitions < 1 or warmup < 0 or budget <= 0:
        raise ValueError("repetitions and budget must be positive, warmup non-negative")
    started_utc = datetime.now(UTC).isoformat(timespec="seconds")
    cells = {case["id"]: {"id": case["id"], "family": case["family"],
                          "expected": case["expected"], "width": case["left"].width,
                          "gates": [len(case["left"].gates), len(case["right"].gates)],
                          "samples": {arm: [] for arm in ARMS}} for case in selected}
    for _ in range(warmup):
        for case in selected:
            for arm in ARMS:
                _trial(arm, case, budget)
    rng = random.Random(seed)
    order = list(selected)
    for repetition in range(repetitions):
        rng.shuffle(order)
        for case in order:
            arms = list(ARMS)
            rng.shuffle(arms)
            for position, arm in enumerate(arms):
                sample = _trial(arm, case, budget)
                sample.update(repetition=repetition, position=position)
                cells[case["id"]]["samples"][arm].append(sample)
                if progress:
                    print(f"{repetition} {case['id']:<46} {arm:<21} {sample['outcome']:<12} "
                          f"{sample['seconds'] * 1000:9.1f} ms", file=sys.stderr, flush=True)
    return {
        "schema_version": SCHEMA_VERSION, "kind": KIND,
        "plan": "docs/plans/2026-11-29-performance-roadmap.md, lot S3 "
                "(protocol amendment of 2026-11-30)",
        "claim": "none: measurement record only; see the module docstring",
        "started_utc": started_utc,
        "finished_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "configuration": {"repetitions": repetitions, "seed": seed, "budget_seconds": budget,
                          "warmup": warmup, "arms": list(ARMS),
                          "cells": [case["id"] for case in selected],
                          "worker_memory_bytes": WORKER_MEMORY_BYTES,
                          "partition_read": "development"},
        "environment": machine(), "receipt": receipt(), "peak_rss_kib": _peak_rss_kib(),
        "cells": list(cells.values()),
    }


def _charged(sample: dict, budget: float) -> float:
    """Seconds of one trial for the ratios: an undecided trial counts at the budget."""
    return sample["seconds"] if sample["outcome"] in DECIDED else budget


def paired_ratios(cell: dict, arm: str, budget: float) -> list[float]:
    """Per repetition, ``arm`` seconds over the baseline's seconds in the same repetition."""
    base = {s["repetition"]: _charged(s, budget) for s in cell["samples"][BASELINE]}
    return [_charged(s, budget) / base[s["repetition"]] for s in cell["samples"][arm]
            if base.get(s["repetition"], 0) > 0]


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _reading(rows: list[dict], arm: str, threshold: float) -> dict:
    ratios = [row["ratios"][arm] for row in rows if row["ratios"][arm] is not None]
    slower = [row["id"] for row in rows
              if row["ratios"][arm] is not None and row["ratios"][arm] > threshold]
    median = _median(ratios)
    return {"cells_with_ratio": len(ratios), "median_ratio": median,
            "min_ratio": min(ratios) if ratios else None,
            "max_ratio": max(ratios) if ratios else None, "slower_cells": slower,
            "rule_met": (median is not None and len(ratios) == len(rows)
                         and median <= MEDIAN_RULE and not slower)}


def decision(record: dict) -> dict:
    """The amended S3 rule, read from a record (see the module docstring)."""
    budget = record["configuration"]["budget_seconds"]
    rows = []
    for cell in record["cells"]:
        ratios = {arm: _median(paired_ratios(cell, arm, budget)) for arm in ARMS[1:]}
        censored = {arm: sum(s["outcome"] not in DECIDED for s in cell["samples"][arm])
                    for arm in ARMS}
        rows.append({"id": cell["id"], "expected": cell["expected"], "ratios": ratios,
                     "censored": censored,
                     "trials": {arm: len(cell["samples"][arm]) for arm in ARMS}})
    aa = [row["ratios"][AA] for row in rows if row["ratios"][AA] is not None]
    worst_aa = max(aa) if aa else None
    threshold = SLOWER_FLOOR if worst_aa is None else max(SLOWER_FLOOR, worst_aa)
    repetitions = record["configuration"]["repetitions"]
    missing = [identifier for identifier in CELLS if identifier not in {r["id"] for r in rows}]
    problems = []
    if missing:
        problems.append(f"{len(CELLS) - len(missing)} of {len(CELLS)} frozen cells")
    if repetitions < MIN_REPETITIONS:
        problems.append(f"{repetitions} repetition(s), fewer than {MIN_REPETITIONS}")
    deciding = _reading(rows, DECIDING, threshold)
    if problems:
        verdict = "not a decision (" + "; ".join(problems) + ")"
    else:
        verdict = "rule met" if deciding["rule_met"] else "rule not met"
    return {
        "rule": (f"median over the cells of {DECIDING}/{BASELINE} <= {MEDIAN_RULE}, and no cell "
                 f"slower: ratio > max({SLOWER_FLOOR}, worst A/A cell ratio)"),
        "complete": not problems, "repetitions": repetitions, "missing_cells": missing,
        "worst_aa_ratio": worst_aa, "slower_threshold": threshold,
        DECIDING: deciding, "isolated_glucose": _reading(rows, "isolated_glucose", threshold),
        "cells": rows, "verdict": verdict,
    }


def _ms(value: float | None) -> str:
    return "—" if value is None else f"{value * 1e3:.1f}"


def _ratio(value: float | None) -> str:
    return "—" if value is None else f"{value:.3f}"


def _median_of(samples: list[dict], key: Callable[[dict], float | None]) -> float | None:
    return _median([v for v in (key(s) for s in samples if s["outcome"] in DECIDED)
                    if v is not None])


def _startup(sample: dict) -> float | None:
    """Worker wall time not spent in the child's reported solve: start-up, parsing, transport."""
    solve = sample.get("worker_solve_seconds")
    worker = sample.get("stages", {}).get("worker")
    return None if solve is None or worker is None else worker - solve


def report(record: dict) -> str:
    """Markdown: configuration, per-cell times and ratios, conversion overhead, the rule."""
    result = decision(record)
    environment, source = record["environment"], record["receipt"]
    configuration = record["configuration"]
    peak = record["peak_rss_kib"]
    header = (f"Run {record['started_utc']} to {record['finished_utc']}: "
              f"{configuration['repetitions']} repetition(s), seed {configuration['seed']}, "
              f"budget {configuration['budget_seconds']} s per trial, warm-up "
              f"{configuration['warmup']}; {environment['cpu_model']}, "
              f"{environment['cpu_count']} CPUs, Python {environment['python_version']}, "
              f"python-sat {source['python_sat']}; SymQ {source['symq_version']} commit "
              f"{source['git_commit']} (dirty: {source['git_dirty']}). Peak RSS: harness "
              f"{peak['self']} KiB, largest child {peak['children']} KiB.")
    lines = [header, "",
             "| cell | expected | " + " | ".join(f"{arm} ms (censored)" for arm in ARMS) + " |",
             "| --- | --- | " + " | ".join("---:" for _ in ARMS) + " |"]
    for cell, row in zip(record["cells"], result["cells"], strict=True):
        times = [(f"{_ms(_median_of(cell['samples'][arm], lambda s: s['seconds']))} "
                  f"({row['censored'][arm]}/{row['trials'][arm]})") for arm in ARMS]
        lines.append(f"| `{cell['id']}` | {cell['expected']} | " + " | ".join(times) + " |")
    lines += ["", "| cell | A/A ratio | isolated_glucose ratio | isolated_cadical ratio | slower |",
              "| --- | ---: | ---: | ---: | --- |"]
    for row in result["cells"]:
        slower = "yes" if row["id"] in result[DECIDING]["slower_cells"] else "no"
        lines.append(f"| `{row['id']}` | {_ratio(row['ratios'][AA])} | "
                     f"{_ratio(row['ratios']['isolated_glucose'])} | "
                     f"{_ratio(row['ratios'][DECIDING])} | {slower} |")
    overhead = ("Conversion overhead of the isolated arms (median ms over decided trials; "
                "`child solve` is reported by the untrusted child, `start-up and transport` is "
                "the worker wall time minus it):")
    lines += ["", overhead, "",
              ("| cell | arm | export | worker wall | child solve | start-up and transport "
               "| replay |"),
              "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
    for cell in record["cells"]:
        for arm in ("isolated_glucose", DECIDING):
            samples = cell["samples"][arm]
            lines.append(
                f"| `{cell['id']}` | {arm} | "
                f"{_ms(_median_of(samples, lambda s: s['stages'].get('export')))} | "
                f"{_ms(_median_of(samples, lambda s: s['stages'].get('worker')))} | "
                f"{_ms(_median_of(samples, lambda s: s.get('worker_solve_seconds')))} | "
                f"{_ms(_median_of(samples, _startup))} | "
                f"{_ms(_median_of(samples, lambda s: s['stages'].get('replay')))} |")
    deciding, glucose = result[DECIDING], result["isolated_glucose"]
    slower_cells = ", ".join(f"`{c}`" for c in deciding["slower_cells"]) or "none"
    lines += [
        "",
        (f"Rule: {result['rule']}. Worst A/A cell ratio {_ratio(result['worst_aa_ratio'])}, "
         f"so a cell is slower above {_ratio(result['slower_threshold'])}."),
        (f"- `{DECIDING}`: median cell ratio {_ratio(deciding['median_ratio'])} (range "
         f"{_ratio(deciding['min_ratio'])}–{_ratio(deciding['max_ratio'])}), slower cells: "
         f"{slower_cells}."),
        (f"- `isolated_glucose` (information): median cell ratio "
         f"{_ratio(glucose['median_ratio'])} (range {_ratio(glucose['min_ratio'])}–"
         f"{_ratio(glucose['max_ratio'])})."),
        f"- Reading: **{result['verdict']}**.",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repetitions", type=int, default=DEFAULT_REPETITIONS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--budget", type=float, default=DEFAULT_BUDGET,
                        help="seconds per trial, for every arm")
    parser.add_argument("--warmup", type=int, default=1, help="untimed passes before timing")
    parser.add_argument("--cell", action="append", default=[], choices=CELLS,
                        help="run only this frozen cell (repeatable)")
    parser.add_argument("--list", action="store_true", help="list the frozen cells and exit")
    parser.add_argument("--progress", action="store_true")
    parser.add_argument("--output", type=Path, help="write the JSON record here")
    parser.add_argument("--report", type=Path, help="print the report of a recorded run")
    args = parser.parse_args(argv)
    if args.report is not None:
        print(report(json.loads(args.report.read_text("utf-8"))))
        return 0
    if args.list:
        for identifier in CELLS:
            print(identifier)
        return 0
    if args.repetitions < 1 or args.budget <= 0 or args.warmup < 0:
        parser.error("repetitions and budget must be positive, warmup non-negative")
    try:
        import resource
    except ImportError:  # not POSIX: the isolated arms report "unsupported" anyway
        pass
    else:
        resource.setrlimit(resource.RLIMIT_AS, (HARNESS_ADDRESS_SPACE, HARNESS_ADDRESS_SPACE))
    selected = cases(tuple(args.cell) if args.cell else CELLS)
    record = run(selected, repetitions=args.repetitions, seed=args.seed, budget=args.budget,
                 warmup=args.warmup, progress=args.progress)
    if args.output is not None:
        args.output.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n", "utf-8")
    print(report(record))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
