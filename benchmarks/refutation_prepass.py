"""Paired measurement of the bit-parallel refutation pre-pass (roadmap lot R1).

For each development pair of ``benchmarks.perf_families`` and each engine, one repetition runs
the engine alone and the pre-pass followed by the engine, in a randomized order:

* ``sat``: ``check_sat_equivalence`` against ``symq.labs.bit_parallel.refute_then_sat``;
* ``zdd-native``: ``check_equivalence`` against ``refute_then_check``.

Every decisive verdict is checked against the frozen label. The summary applies the stop rule
predeclared in the roadmap: adopt the pre-pass as a *recommended opt-in* only if its median
end-to-end gain on different pairs is at least 20 % and its overhead on equivalent pairs is at
most 5 % at the median and 10 % in the worst case, per engine. Censored trials (timeouts,
exceeded budgets) are counted, never dropped; a pair the engine alone cannot decide but the
pre-pass refutes is reported as *rescued*, outside the ratios.

    python -m benchmarks.refutation_prepass --output prepass.json
    python -m benchmarks.refutation_prepass --report prepass.json
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from pathlib import Path

from symq import Budget, ResourceLimitExceeded, check_equivalence
from symq.labs.bit_parallel import DEFAULT_LANES, refute_then_check, refute_then_sat
from symq.sat import Contract, check_sat_equivalence

try:  # ``python -m benchmarks.refutation_prepass``
    from . import perf_families
    from .environment import machine, receipt
    from .stage_profile import _cap_address_space, _peak_rss_kib
except ImportError:  # executed as a script
    import perf_families  # type: ignore[no-redef]
    from environment import machine, receipt  # type: ignore[no-redef]
    from stage_profile import _cap_address_space, _peak_rss_kib  # type: ignore[no-redef]

ENGINES = ("sat", "zdd-native")
MODES = ("alone", "prepass")
STOP_RULE = {"different_median_ratio_max": 0.80, "equivalent_median_ratio_max": 1.05,
             "equivalent_worst_ratio_max": 1.10}


def _trial(engine: str, mode: str, pair, seconds: float, max_nodes: int, lanes: int) -> dict:
    left, right = pair.left, pair.right
    started = time.perf_counter()
    answered_by = engine
    if engine == "sat":
        if mode == "alone":
            verdict = check_sat_equivalence(left, right, Contract(), Budget(max_seconds=seconds))
        else:
            verdict = refute_then_sat(left, right, Contract(), Budget(max_seconds=seconds),
                                      lanes=lanes)
            if verdict.solver == "bit-parallel" and verdict.outcome == "different":
                answered_by = "bit-parallel"  # a refutation, not a pre-pass timeout
        outcome = verdict.outcome
    else:
        budget = Budget(max_seconds=seconds, max_nodes=max_nodes)
        try:
            if mode == "alone":
                result = check_equivalence(left, right, backend="zdd-native", budget=budget)
            else:
                result = refute_then_check(left, right, budget=budget, lanes=lanes)
                answered_by = result.backend if result.backend == "bit-parallel" else engine
            outcome = "equivalent" if result.equivalent else "different"
        except ResourceLimitExceeded as error:
            outcome = f"censored:{error.resource}"
    seconds_taken = time.perf_counter() - started
    if outcome in ("equivalent", "different") and outcome != pair.expected:
        raise AssertionError(f"{pair.id} {engine} {mode}: {outcome}, expected {pair.expected}")
    if outcome == "inconclusive":
        outcome = "censored:time"
    return {"outcome": outcome, "seconds": seconds_taken, "answered_by": answered_by}


def run(*, repetitions: int, seconds: float, max_nodes: int, lanes: int, seed: int,
        engines: tuple[str, ...], only: tuple[str, ...] | None = None,
        progress: bool = True) -> dict:
    pairs = [p for p in perf_families.pairs("development") if only is None or p.id in only]
    cells = {(p.id, engine): {"id": p.id, "family": p.family, "expected": p.expected,
                              "kind": p.id.rsplit("-", 1)[1], "engine": engine,
                              "width": p.left.width, "alone": [], "prepass": []}
             for p in pairs for engine in engines}
    for pair in pairs:  # one untimed warm-up per cell and mode
        for engine in engines:
            for mode in MODES:
                _trial(engine, mode, pair, seconds, max_nodes, lanes)
    rng = random.Random(seed)
    for repetition in range(repetitions):
        order = [(p, e, m) for p in pairs for e in engines for m in MODES]
        rng.shuffle(order)
        for pair, engine, mode in order:
            cells[(pair.id, engine)][mode].append(
                _trial(engine, mode, pair, seconds, max_nodes, lanes))
        if progress:
            print(f"repetition {repetition + 1}/{repetitions} done", file=sys.stderr, flush=True)
    return {"name": "symq-refutation-prepass-v1",
            "configuration": {"repetitions": repetitions, "seconds": seconds,
                              "max_nodes": max_nodes, "lanes": lanes, "seed": seed,
                              "engines": list(engines), "warmup": 1,
                              "only": None if only is None else sorted(only),
                              "stop_rule": STOP_RULE},
            "environment": machine(), "receipt": receipt(), "peak_rss_kib": _peak_rss_kib(),
            "cells": list(cells.values())}


def _decisive(trials: list[dict]) -> list[float]:
    return [t["seconds"] for t in trials if not t["outcome"].startswith("censored")]


def cell_summary(cell: dict) -> dict:
    alone, prepass = _decisive(cell["alone"]), _decisive(cell["prepass"])
    complete_alone = len(alone) == len(cell["alone"])
    complete_prepass = len(prepass) == len(cell["prepass"])
    refuted = sum(t["answered_by"] == "bit-parallel" for t in cell["prepass"])
    summary = {"alone": statistics.median(alone) if alone else None,
               "prepass": statistics.median(prepass) if prepass else None,
               "refuted": refuted, "trials": len(cell["prepass"]),
               "censored_alone": len(cell["alone"]) - len(alone),
               "censored_prepass": len(cell["prepass"]) - len(prepass)}
    if summary["alone"] and complete_alone and not complete_prepass:
        # The engine alone decides every trial but the pre-pass arm does not: censored trials
        # are counted, never dropped, so this cell fails any bound.
        summary["ratio"] = float("inf")
    elif summary["alone"] and summary["prepass"] and complete_alone:
        summary["ratio"] = summary["prepass"] / summary["alone"]
    else:
        summary["ratio"] = None
    summary["rescued"] = (not alone) and bool(prepass)
    return summary


def decision(record: dict) -> dict:
    """The predeclared stop rule, per engine."""
    result = {}
    for engine in record["configuration"]["engines"]:
        cells = [c for c in record["cells"] if c["engine"] == engine]
        different = [cell_summary(c)["ratio"] for c in cells if c["expected"] == "different"]
        equivalent = [cell_summary(c)["ratio"] for c in cells if c["expected"] == "equivalent"]
        different = [r for r in different if r is not None]
        equivalent = [r for r in equivalent if r is not None]
        entry = {
            "different_pairs": len(different),
            "different_median_ratio": statistics.median(different) if different else None,
            "equivalent_pairs": len(equivalent),
            "equivalent_median_ratio": statistics.median(equivalent) if equivalent else None,
            "equivalent_worst_ratio": max(equivalent) if equivalent else None,
            "rescued": sum(cell_summary(c)["rescued"] for c in cells),
        }
        entry["adopt"] = bool(
            different and equivalent
            and entry["different_median_ratio"] <= STOP_RULE["different_median_ratio_max"]
            and entry["equivalent_median_ratio"] <= STOP_RULE["equivalent_median_ratio_max"]
            and entry["equivalent_worst_ratio"] <= STOP_RULE["equivalent_worst_ratio_max"])
        result[engine] = entry
    return result


def _ms(value: float | None) -> str:
    return "—" if value is None else f"{value * 1e3:.3g}"


def report(record: dict) -> str:
    lines = ["| pair | engine | alone ms | pre-pass ms | ratio | refuted | censored (alone/pre) |",
             "| --- | --- | ---: | ---: | ---: | ---: | --- |"]
    for cell in record["cells"]:
        s = cell_summary(cell)
        ratio = "rescued" if s["rescued"] else ("—" if s["ratio"] is None else f"{s['ratio']:.3f}")
        lines.append(f"| `{cell['id']}` | {cell['engine']} | {_ms(s['alone'])} | "
                     f"{_ms(s['prepass'])} | {ratio} | {s['refuted']}/{s['trials']} | "
                     f"{s['censored_alone']}/{s['censored_prepass']} |")
    lines += ["", ("| engine | different: median ratio (n) | equivalent: median / worst ratio (n) "
                   "| rescued | stop rule |"), "| --- | ---: | ---: | ---: | --- |"]
    for engine, d in decision(record).items():
        def fmt(value):
            return "—" if value is None else f"{value:.3f}"
        lines.append(f"| {engine} | {fmt(d['different_median_ratio'])} ({d['different_pairs']}) | "
                     f"{fmt(d['equivalent_median_ratio'])} / {fmt(d['equivalent_worst_ratio'])} "
                     f"({d['equivalent_pairs']}) | {d['rescued']} | "
                     f"{'adopt' if d['adopt'] else 'do not adopt'} |")
    return "\n".join(lines)


def evidence(record: dict) -> str:
    """The summary block of the R1 evidence page, derived from a record (checked by the tests)."""
    lines = []
    for engine, d in decision(record).items():
        cells = [c for c in record["cells"] if c["engine"] == engine]
        different = [c for c in cells if c["expected"] == "different"]
        rare = [c for c in different if c["kind"] == "rare"]

        def always(group):
            return sum(all(t["answered_by"] == "bit-parallel" for t in c["prepass"])
                       for c in group)

        lines.append(f"- `{engine}`: the pre-pass refuted {always(different)} of "
                     f"{len(different)} different pairs on every trial ({always(rare)} of "
                     f"{len(rare)} rare-difference mutants); {d['rescued']} pairs the engine "
                     "alone could not decide within budget were rescued.")
        failed = []
        if d["different_median_ratio"] is None or (
                d["different_median_ratio"] > STOP_RULE["different_median_ratio_max"]):
            failed.append("different-pair median")
        if d["equivalent_median_ratio"] is None or (
                d["equivalent_median_ratio"] > STOP_RULE["equivalent_median_ratio_max"]):
            failed.append("equivalent-pair median")
        if d["equivalent_worst_ratio"] is None or (
                d["equivalent_worst_ratio"] > STOP_RULE["equivalent_worst_ratio_max"]):
            failed.append("equivalent-pair worst case")
        worst = max(((cell_summary(c)["ratio"], c) for c in cells
                     if c["expected"] == "equivalent" and cell_summary(c)["ratio"] is not None),
                    key=lambda item: item[0], default=(None, None))[1]
        detail = ""
        if worst is not None:
            s = cell_summary(worst)
            detail = (f"; worst equivalent pair `{worst['id']}`: {_ms(s['alone'])} ms alone, "
                      f"{_ms(s['prepass'])} ms with the pre-pass")
        lines.append(f"  - stop rule: {'adopt' if d['adopt'] else 'do not adopt'}"
                     + (f" (fails: {', '.join(failed)})" if failed else "") + detail + ".")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repetitions", type=int, default=15)
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument("--max-nodes", type=int, default=4_000_000)
    parser.add_argument("--lanes", type=int, default=DEFAULT_LANES)
    parser.add_argument("--seed", type=int, default=2026112902)
    parser.add_argument("--engines", nargs="+", choices=ENGINES, default=list(ENGINES))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args(argv)
    if args.report is not None:
        print(report(json.loads(args.report.read_text("utf-8"))))
        return 0
    if args.evidence is not None:
        print(evidence(json.loads(args.evidence.read_text("utf-8"))))
        return 0
    if args.repetitions < 1 or args.seconds <= 0 or args.lanes < 1:
        parser.error("repetitions, seconds and lanes must be positive")
    _cap_address_space(6 << 30)
    record = run(repetitions=args.repetitions, seconds=args.seconds, max_nodes=args.max_nodes,
                 lanes=args.lanes, seed=args.seed, engines=tuple(args.engines))
    if args.output is not None:
        args.output.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n", "utf-8")
    print(report(record))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
