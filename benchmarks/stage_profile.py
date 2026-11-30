"""Stage profile of the SAT miter and the native ZDD check (lot M0, 2026-11-29 roadmap).

The roadmap's lots target different stages of a check: the Python Tseitin encoding, loading
clauses into the solver, the solver's search, witness replay, or the symbolic simulation. This
harness times those stages separately, so each lot can be motivated (or dropped) by measured
data instead of by a single end-to-end number.

For every pair and engine, one repetition runs two trials in a randomized order:

* ``staged``: the same steps as the public call, timed between steps. For SAT these are the
  steps of ``symq.sat.check_sat_equivalence`` with a deadline (validation, encoding with polling,
  chunked clause loading, search, model extraction, witness replay, cleanup). For ``zdd-native``
  they are those of ``symq.check_equivalence`` (manager construction, simulation of each circuit,
  comparison with witness replay).
* ``public``: the public call itself, timed end to end, as a check that the stages add up.

Every verdict is checked against the pair's expected outcome; a wrong decisive verdict aborts the
run. Timeouts and exceeded budgets are recorded as censored trials, never dropped. Peak RSS is
the process high-water mark (``ru_maxrss``), not a per-trial figure; the harness caps its own
address space so an exploding diagram cannot exhaust the machine.

This is a profile, not a speed comparison: it measures the reference tree only. Commands::

    python -m benchmarks.stage_profile --output stage.json
    python -m benchmarks.stage_profile --report stage.json
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path

from symq import Budget, ResourceLimitExceeded, check_equivalence
from symq.circuit import Circuit
from symq.sat import Contract, check_sat_equivalence

try:  # ``python -m benchmarks.stage_profile``
    from . import perf_families
    from .environment import machine, receipt
except ImportError:  # executed as a script
    import perf_families  # type: ignore[no-redef]
    from environment import machine, receipt  # type: ignore[no-redef]

ENGINES = ("sat", "zdd-native")
SAT_STAGES = ("validate", "encode", "load", "solve", "model", "replay", "cleanup")
ZDD_STAGES = ("manager", "simulate_left", "simulate_right", "compare")
COMPARATIVE_CLASSICAL = (
    "kmb-gf16-original-vs-tower", "kmb-gf64-original-vs-tower", "kmb-gf16-target-flip-mutant",
    "qcec-rd73-commuting-variant", "qcec-rd73-final-x-mutant", "borrowed-dirty-roundtrip",
    "borrowed-dirty-missing-uncompute", "uncompute-nonlinear-roundtrip",
    "uncompute-nonlinear-missing-gate",
)
ADDRESS_SPACE_BYTES = 6 << 30


class _Deadline(Exception):
    """The trial's deadline passed inside a staged step."""


def sat_staged(left: Circuit, right: Circuit, contract: Contract, seconds: float) -> dict:
    """The steps of ``check_sat_equivalence`` with a deadline, timed one by one."""
    from symq.sat._solve import solve_with_deadline
    from symq.sat.encoding import Encoder, _solver_factory
    from symq.sat.miter import _CLAUSE_CHUNK, _checked_model, _encode_miter, _validate_miter_inputs

    clock = time.perf_counter
    marks = [clock()]
    deadline = marks[0] + seconds
    stages: dict[str, float] = {}

    def lap(name: str) -> None:
        marks.append(clock())
        stages[name] = marks[-1] - marks[-2]

    def poll() -> None:
        if clock() >= deadline:
            raise _Deadline

    _validate_miter_inputs(left, right, contract)
    factory = _solver_factory()
    if factory is None:
        raise RuntimeError("no interruptible SAT solver installed")
    lap("validate")
    encoder = Encoder()
    try:
        miter = _encode_miter(left, right, contract, encoder, poll)
    except _Deadline:
        lap("encode")
        return {"outcome": "timeout", "stage": "encode", "stages": stages}
    encoder.add(*miter.difference)
    lap("encode")
    clauses = encoder.clauses
    chunked = len(clauses) > _CLAUSE_CHUNK
    solver = factory(bootstrap_with=clauses[:_CLAUSE_CHUNK] if chunked else clauses)
    outcome = "timeout"
    stage = None
    try:
        loaded = _CLAUSE_CHUNK if chunked else len(clauses)
        while loaded < len(clauses) and clock() < deadline:
            solver.append_formula(clauses[loaded:loaded + _CLAUSE_CHUNK], no_return=True)
            loaded += _CLAUSE_CHUNK
        lap("load")
        if loaded < len(clauses):
            stage = "load"
        else:
            answer, timed_out = solve_with_deadline(solver, deadline)
            lap("solve")
            if timed_out or answer is None:
                stage = "solve"
            elif answer is False:
                outcome = "equivalent"
            else:
                model = solver.get_model()
                lap("model")
                _checked_model(left, right, contract, model, miter.inputs, encoder, "profile")
                lap("replay")
                outcome = "different"
    finally:
        solver.delete()
        lap("cleanup")
    if outcome in ("equivalent", "different") and clock() >= deadline:
        outcome, stage = "timeout", "late"  # decided, but after the deadline: censored
    return {"outcome": outcome, "stage": stage,
            "stages": stages, "variables": encoder.next_variable - 1, "clauses": len(clauses)}


def zdd_staged(left: Circuit, right: Circuit, budget: Budget) -> dict:
    """The steps of ``check_equivalence(backend="zdd-native")``, timed one by one."""
    from symq.backends import make_algebra, simulate
    from symq.equivalence import _compare

    clock = time.perf_counter
    marks = [clock()]
    stages: dict[str, float] = {}

    def lap(name: str) -> None:
        marks.append(clock())
        stages[name] = marks[-1] - marks[-2]

    try:
        algebra = make_algebra("zdd-native", left.width, budget)
    except ResourceLimitExceeded as error:
        lap("manager")
        return {"outcome": "resource_exceeded", "stage": str(error.resource), "stages": stages,
                "nodes": None}
    lap("manager")
    try:
        outputs_left = simulate(left, algebra)
        lap("simulate_left")
        outputs_right = simulate(right, algebra)
        lap("simulate_right")
        # The comparison calls the native xor/min_monomial, which enforce the same budget.
        result = _compare(algebra, left, right, outputs_left, outputs_right, algebra.stats)
        lap("compare")
    except ResourceLimitExceeded as error:
        lap(next(name for name in ZDD_STAGES[1:] if name not in stages))
        return {"outcome": "resource_exceeded", "stage": str(error.resource), "stages": stages,
                "nodes": algebra.node_count}
    info = algebra.cache_info()
    return {"outcome": "equivalent" if result.equivalent else "different", "stage": None,
            "stages": stages, "nodes": algebra.node_count,
            "cache_misses": info.get("misses"), "cache_capacity": info.get("capacity")}


def sat_public(left: Circuit, right: Circuit, contract: Contract, seconds: float) -> dict:
    verdict = check_sat_equivalence(left, right, contract, Budget(max_seconds=seconds))
    outcome = verdict.outcome if verdict.outcome != "inconclusive" else "timeout"
    return {"outcome": outcome, "variables": verdict.variables, "clauses": verdict.clauses}


def zdd_public(left: Circuit, right: Circuit, budget: Budget) -> dict:
    try:
        result = check_equivalence(left, right, backend="zdd-native", budget=budget)
    except ResourceLimitExceeded as error:
        return {"outcome": "resource_exceeded", "stage": str(error.resource)}
    return {"outcome": "equivalent" if result.equivalent else "different"}


def _cases(source: str, partition: str) -> list[dict]:
    """Pairs as ``{id, family, expected, left, right}``; development material only by default."""
    cases: list[dict] = []
    if source in ("families", "all"):
        for pair in perf_families.pairs(partition):
            cases.append({"id": pair.id, "family": pair.family, "expected": pair.expected,
                          "left": pair.left, "right": pair.right})
    if source in ("comparative", "all"):
        if partition != "development":
            raise ValueError("the comparative pilot cases are development material only")
        try:
            from .comparative import load_manifest
            from .comparative_worker import build_case
        except ImportError:  # executed as a script
            from comparative import load_manifest  # type: ignore[no-redef]
            from comparative_worker import build_case  # type: ignore[no-redef]
        declared = {case["id"]: case for case in load_manifest()["cases"]}
        for identifier in COMPARATIVE_CLASSICAL:
            case = declared[identifier]
            left, right, _ = build_case(case)
            cases.append({"id": identifier, "family": f"comparative-{case['family']}",
                          "expected": case["expected"], "left": left, "right": right})
    return cases


def _trial(engine: str, mode: str, case: dict, seconds: float, max_nodes: int) -> dict:
    left, right = case["left"], case["right"]
    budget = Budget(max_seconds=seconds, max_nodes=max_nodes)
    runners: dict[tuple[str, str], Callable[[], dict]] = {
        ("sat", "staged"): lambda: sat_staged(left, right, Contract(), seconds),
        ("sat", "public"): lambda: sat_public(left, right, Contract(), seconds),
        ("zdd-native", "staged"): lambda: zdd_staged(left, right, budget),
        ("zdd-native", "public"): lambda: zdd_public(left, right, budget),
    }
    started = time.perf_counter()
    record = runners[(engine, mode)]()
    record["seconds"] = time.perf_counter() - started
    if record["outcome"] in ("equivalent", "different") and record["outcome"] != case["expected"]:
        raise AssertionError(f"{case['id']} {engine} {mode}: {record['outcome']} "
                             f"but {case['expected']} expected")
    return record


def _cap_address_space(limit: int) -> None:
    """Cap the address space at ``limit``, never above an existing hard limit; best effort."""
    try:
        import resource
    except ImportError:  # not POSIX: run without the cap
        return
    try:
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        cap = limit if hard == resource.RLIM_INFINITY else min(limit, hard)
        resource.setrlimit(resource.RLIMIT_AS, (cap, hard))
    except (ValueError, OSError):  # a stricter limit is already in force
        pass


def _peak_rss_kib() -> int | None:
    try:
        import resource
    except ImportError:  # not POSIX
        return None
    peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return peak // 1024 if sys.platform == "darwin" else peak  # bytes on macOS, KiB on Linux


def run(*, source: str, partition: str, repetitions: int, seconds: float, max_nodes: int,
        seed: int, engines: tuple[str, ...], only: tuple[str, ...] | None = None,
        progress: bool = True) -> dict:
    from datetime import UTC, datetime

    started_utc = datetime.now(UTC).isoformat(timespec="seconds")
    cases = [case for case in _cases(source, partition) if only is None or case["id"] in only]
    if only is not None and len(cases) != len(set(only)):
        raise ValueError("unknown pair identifier in only=")
    cells = [(case, engine) for case in cases for engine in engines]
    results: dict[str, dict] = {
        f"{case['id']}|{engine}": {"id": case["id"], "family": case["family"],
                                   "expected": case["expected"], "engine": engine,
                                   "width": case["left"].width,
                                   "gates": [len(case["left"].gates), len(case["right"].gates)],
                                   "staged": [], "public": []}
        for case, engine in cells
    }
    for case, engine in cells:  # one untimed warm-up per cell
        _trial(engine, "staged", case, seconds, max_nodes)
    rng = random.Random(seed)
    for repetition in range(repetitions):
        order = [(case, engine, mode) for case, engine in cells for mode in ("staged", "public")]
        rng.shuffle(order)
        for case, engine, mode in order:
            results[f"{case['id']}|{engine}"][mode].append(
                _trial(engine, mode, case, seconds, max_nodes))
        if progress:
            print(f"repetition {repetition + 1}/{repetitions} done", file=sys.stderr, flush=True)
    return {
        "name": "symq-stage-profile-v1",
        "configuration": {"source": source, "partition": partition, "repetitions": repetitions,
                          "seconds": seconds, "max_nodes": max_nodes, "seed": seed,
                          "engines": list(engines), "warmup": 1,
                          "only": None if only is None else sorted(only),
                          "address_space_bytes": ADDRESS_SPACE_BYTES},
        "started_utc": started_utc,
        "finished_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "environment": machine(),
        "receipt": receipt(),
        "peak_rss_kib": _peak_rss_kib(),
        "cells": list(results.values()),
    }


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def summarize(cell: dict) -> dict:
    """Medians per stage over decisive staged trials, the public median and the stage shares."""
    names = SAT_STAGES if cell["engine"] == "sat" else ZDD_STAGES
    decisive = [t for t in cell["staged"] if t["outcome"] in ("equivalent", "different")]
    public = [t["seconds"] for t in cell["public"] if t["outcome"] in ("equivalent", "different")]
    stages = {name: _median([t["stages"].get(name, 0.0) for t in decisive]) for name in names}
    total = _median([sum(t["stages"].values()) for t in decisive])
    shares = ({name: (value or 0.0) / total for name, value in stages.items()}
              if total else {})
    censored = len(cell["staged"]) - len(decisive) + len(cell["public"]) - len(public)
    return {"stages": stages, "staged_total": total, "public": _median(public),
            "shares": shares, "censored": censored,
            "trials": len(cell["staged"]) + len(cell["public"])}


def dominant(cell: dict, summary: dict) -> str:
    """The roadmap decision class of one cell (see the M0 evidence page)."""
    if not summary["shares"]:
        return "censored"
    shares = summary["shares"]
    if cell["engine"] == "sat":
        front = shares.get("validate", 0) + shares.get("encode", 0) + shares.get("load", 0)
        if shares.get("solve", 0) >= 0.5:
            return "search"
        if front >= 0.5:
            return "encoding+loading"
        return "mixed"
    simulate_share = shares.get("simulate_left", 0) + shares.get("simulate_right", 0)
    return "simulation" if simulate_share >= 0.5 else "overhead"


def _ms(value: float | None) -> str:
    return "—" if value is None else f"{value * 1e3:.3g}"


def report(record: dict) -> str:
    """Markdown tables for the evidence page."""
    lines = []
    for engine, names in (("sat", SAT_STAGES), ("zdd-native", ZDD_STAGES)):
        cells = [cell for cell in record["cells"] if cell["engine"] == engine]
        if not cells:
            continue
        lines.append(f"### `{engine}` (median ms over decisive staged trials)\n")
        header = ["pair", "w", *names, "staged", "public", "class", "censored"]
        lines.append("| " + " | ".join(header) + " |")
        lines.append("| " + " | ".join(["---"] * 2 + ["---:"] * (len(header) - 4) + ["---"] * 2)
                     + " |")
        for cell in cells:
            summary = summarize(cell)
            row = [f"`{cell['id']}`", str(cell["width"]),
                   *(_ms(summary["stages"][name]) for name in names),
                   _ms(summary["staged_total"]), _ms(summary["public"]),
                   dominant(cell, summary), f"{summary['censored']}/{summary['trials']}"]
            lines.append("| " + " | ".join(row) + " |")
        lines.append("")
    return "\n".join(lines)


def _range(values: list[float]) -> str:
    if not values:
        return "n/a (no decisive cell)"
    return f"{statistics.median(values):.3f} (range {min(values):.3f}–{max(values):.3f})"


def _censoring_reason(engine: str, trial: dict) -> str:
    """The limit that censored a trial: ``time`` for any SAT stage, else the native resource."""
    if engine == "sat":
        return "time"
    return str(trial.get("stage") or "unknown")


def evidence(record: dict) -> str:
    """The summary block of the evidence page, derived from a record (checked by the tests)."""
    lines = []
    for engine in record["configuration"]["engines"]:
        cells = [cell for cell in record["cells"] if cell["engine"] == engine]
        summaries = [(cell, summarize(cell)) for cell in cells]
        classes: dict[str, int] = {}
        for cell, summary in summaries:
            name = dominant(cell, summary)
            classes[name] = classes.get(name, 0) + 1
        ratios = [s["staged_total"] / s["public"] for _, s in summaries
                  if s["staged_total"] and s["public"]]
        counts = ", ".join(f"{name} {count}" for name, count in sorted(classes.items()))
        lines.append(f"- `{engine}`: {len(cells)} cells; dominant stage: {counts}; "
                     f"staged/public median ratio {_range(ratios)}.")
        if engine == "sat" and any(s["shares"] for _, s in summaries):
            decided = [(c, s) for c, s in summaries if s["shares"]]
            front = [sum(s["stages"][k] or 0.0 for k in ("validate", "encode", "load"))
                     for _, s in decided]
            solve = [s["stages"]["solve"] or 0.0 for _, s in decided]
            equivalent = [(c, s) for c, s in decided if c["expected"] == "equivalent"]
            searched = sum(dominant(c, s) == "search" for c, s in equivalent)
            lines.append(f"  - validation + encoding + loading: median {_ms(statistics.median(front))} ms, "
                         f"maximum {_ms(max(front))} ms; search: {_ms(min(solve))} to "
                         f"{_ms(max(solve))} ms.")
            lines.append(f"  - equivalent pairs whose time is dominated by search: "
                         f"{searched} of {len(equivalent)}.")
        censored = sorted(cell["id"] for cell, s in summaries if not s["shares"])
        reasons = sorted({_censoring_reason(engine, t) for cell in cells if cell["id"] in censored
                          for t in cell["staged"] + cell["public"]
                          if t["outcome"] not in ("equivalent", "different")})
        if censored:
            lines.append(f"  - censored on every trial ({', '.join(reasons)} limit): "
                         + ", ".join(f"`{name}`" for name in censored) + ".")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", choices=("families", "comparative", "all"), default="all")
    parser.add_argument("--partition", choices=perf_families.PARTITIONS, default="development")
    parser.add_argument("--repetitions", type=int, default=15)
    parser.add_argument("--seconds", type=float, default=5.0, help="per-trial deadline")
    parser.add_argument("--max-nodes", type=int, default=4_000_000)
    parser.add_argument("--seed", type=int, default=2026112901)
    parser.add_argument("--engines", nargs="+", choices=ENGINES, default=list(ENGINES))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--report", type=Path, help="print the tables of a recorded run")
    parser.add_argument("--evidence", type=Path,
                        help="print the summary block of the evidence page for a recorded run")
    parser.add_argument("--allow-holdout", action="store_true",
                        help="required to time the frozen holdout partition")
    args = parser.parse_args(argv)
    if args.report is not None:
        print(report(json.loads(args.report.read_text("utf-8"))))
        return 0
    if args.evidence is not None:
        print(evidence(json.loads(args.evidence.read_text("utf-8"))))
        return 0
    if args.partition == "holdout" and not args.allow_holdout:
        parser.error("the holdout partition is frozen; pass --allow-holdout only in a "
                     "predeclared confirmatory run")
    if args.partition == "holdout" and args.source != "families":
        parser.error("the holdout exists only for the generated families: use --source families")
    if args.repetitions < 1 or args.seconds <= 0:
        parser.error("repetitions and seconds must be positive")
    _cap_address_space(ADDRESS_SPACE_BYTES)
    record = run(source=args.source, partition=args.partition, repetitions=args.repetitions,
                 seconds=args.seconds, max_nodes=args.max_nodes, seed=args.seed,
                 engines=tuple(args.engines))
    text = json.dumps(record, indent=1, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.write_text(text, "utf-8")
    print(report(record))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
