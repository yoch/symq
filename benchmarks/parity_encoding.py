"""Paired, interleaved measurement of the opt-in parity-form miter (roadmap lot S4).

    python -m benchmarks.parity_encoding --output parity.json          # 15 repetitions
    python -m benchmarks.parity_encoding --repetitions 1 --output smoke.json   # smoke run
    python -m benchmarks.parity_encoding --report parity.json          # tables and decision
    python -m benchmarks.parity_encoding --list

Cases (development material only; this harness cannot read the holdout): the 36 development
pairs of ``benchmarks/perf_families_manifest.json`` (``perf_families.pairs("development")``,
digest-checked) and the 9 classical comparative development cases
(``stage_profile._cases("comparative", "development")``), all with the empty contract, as in
the M0 stage profile.

Arms: ``default`` is ``symq.sat.check_sat_equivalence``; ``default_aa`` is the same call again
under another name (the A/A arm of the 2026-11-30 protocol amendment); ``parity_whole`` and
``parity_nearest`` are ``symq.labs.parity_encoding.check_parity_equivalence`` with each
materialization policy. Each repetition visits the cases in an order, and the arms of a case in
an order, drawn from one seeded generator; every trial has its own ``--seconds`` budget. One
untimed warm-up trial precedes the repetitions for each case and arm.

Recorded per case and arm: the closed CNF's variables and clauses (computed once, untimed, and
checked against every decided trial), the peak Python allocation of that untimed encoding
(``tracemalloc``; the solver's native memory is not traced), and per trial the outcome and the
wall time of the call. A decided verdict that differs from the declared outcome aborts the run.
An undecided trial is kept and counted at the trial budget. The record also holds the machine,
the code receipt (``benchmarks.environment``), the process peak RSS and the start and end times.

:func:`decision` applies the predeclared rule: for each parity arm, the geometric mean over
cases of ``median(default) / median(arm)`` must be at least 1.2, and no case may be slower,
where slower means ``median(arm) / median(default)`` above both 1.10 and the worst A/A case
ratio ``median(default_aa) / median(default)`` of the same run. A run with fewer than the
declared repetitions or cases is a smoke run: its decision is printed but is not a result.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
import time
import tracemalloc
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from symq import Budget, Circuit
from symq.labs.parity_encoding import check_parity_equivalence, parity_miter_size
from symq.sat import Contract, build_miter, check_sat_equivalence

try:  # ``python -m benchmarks.parity_encoding``
    from . import stage_profile
    from .environment import machine, receipt
except ImportError:  # executed as a script
    import stage_profile  # type: ignore[no-redef]
    from environment import machine, receipt  # type: ignore[no-redef]

NAME = "symq-parity-encoding-v1"
SCHEMA_VERSION = 1
ARMS = ("default", "default_aa", "parity_whole", "parity_nearest")
BASELINE, AA = "default", "default_aa"
PARITY_ARMS = ("parity_whole", "parity_nearest")
SOURCES = ("families", "comparative")
DECLARED_CASES = 45
DEFAULT_REPETITIONS = 15
DEFAULT_SEED = 2026113004
DEFAULT_SECONDS = 5.0
GAIN_THRESHOLD = 1.2
SLOWER_FLOOR = 1.10


def cases(sources: tuple[str, ...] = SOURCES) -> list[dict]:
    """The declared development cases as ``{id, family, expected, left, right}``."""
    unknown = set(sources) - set(SOURCES)
    if unknown:
        raise ValueError(f"unknown case sources {sorted(unknown)}")
    found: list[dict] = []
    for source in SOURCES:
        if source in sources:
            found += stage_profile._cases(source, "development")
    return found


def _policy(arm: str) -> str:
    return arm.removeprefix("parity_")


def call(arm: str, left: Circuit, right: Circuit, seconds: float):
    """One public call of ``arm`` under a fresh ``seconds`` budget."""
    budget = Budget(max_seconds=seconds)
    if arm in (BASELINE, AA):
        return check_sat_equivalence(left, right, Contract(), budget)
    if arm in PARITY_ARMS:
        return check_parity_equivalence(left, right, Contract(), budget, policy=_policy(arm))
    raise ValueError(f"unknown arm {arm!r}")


def cnf_size(arm: str, left: Circuit, right: Circuit) -> dict:
    """Variables and clauses of the arm's closed miter, and the encoding's peak Python memory."""
    tracemalloc.start()
    try:
        if arm in (BASELINE, AA):
            miter = build_miter(left, right, Contract())
            miter.encoder.add(*miter.difference)
            size = {"variables": miter.encoder.next_variable - 1,
                    "clauses": len(miter.encoder.clauses)}
        else:
            counters = parity_miter_size(left, right, Contract(), policy=_policy(arm))
            size = {"variables": counters["variables"], "clauses": counters["clauses"],
                    "and_variables": counters["and_variables"],
                    "xor_variables": counters["xor_variables"],
                    "difference_literals": counters["difference_literals"],
                    "nearest_reuses": counters["nearest_reuses"]}
        size["python_peak_bytes"] = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return size


def _trial(arm: str, case: dict, seconds: float, size: dict) -> dict:
    started = time.perf_counter()
    verdict = call(arm, case["left"], case["right"], seconds)
    elapsed = time.perf_counter() - started
    record = {"outcome": verdict.outcome, "seconds": elapsed}
    if verdict.outcome in ("equivalent", "different"):
        if verdict.outcome != case["expected"]:
            raise AssertionError(f"{case['id']} {arm}: {verdict.outcome} but "
                                 f"{case['expected']} expected")
        if (verdict.variables, verdict.clauses) != (size["variables"], size["clauses"]):
            raise AssertionError(f"{case['id']} {arm}: CNF size changed between calls")
        if verdict.outcome == "different" and verdict.witness_checked is not True:
            raise AssertionError(f"{case['id']} {arm}: unreplayed witness")
    else:
        record["detail"] = verdict.detail
    return record


def _peak_rss_kib() -> int | None:
    try:
        import resource
    except ImportError:  # not POSIX
        return None
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def run(*, repetitions: int = DEFAULT_REPETITIONS, seconds: float = DEFAULT_SECONDS,
        seed: int = DEFAULT_SEED, sources: tuple[str, ...] = SOURCES,
        only: tuple[str, ...] | None = None, progress: bool = True) -> dict:
    """Measure every declared case and arm; see the module docstring."""
    if repetitions < 1 or seconds <= 0:
        raise ValueError("repetitions and seconds must be positive")
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    rss_start = _peak_rss_kib()
    selected = [case for case in cases(sources) if only is None or case["id"] in only]
    if only is not None and len(selected) != len(set(only)):
        raise ValueError("unknown case identifier in only=")
    cells: dict[str, dict] = {}
    for case in selected:
        sizes = {arm: cnf_size(arm, case["left"], case["right"]) for arm in ARMS}
        cells[case["id"]] = {"id": case["id"], "family": case["family"],
                             "expected": case["expected"], "width": case["left"].width,
                             "gates": [len(case["left"].gates), len(case["right"].gates)],
                             "cnf": sizes, "warmup": {}, "trials": {arm: [] for arm in ARMS}}
        for arm in ARMS:  # untimed warm-up, also a first verdict check
            cells[case["id"]]["warmup"][arm] = _trial(arm, case, seconds, sizes[arm])["outcome"]
    rng = random.Random(seed)
    for repetition in range(repetitions):
        order = list(selected)
        rng.shuffle(order)
        for case in order:
            arms = list(ARMS)
            rng.shuffle(arms)
            cell = cells[case["id"]]
            for arm in arms:
                cell["trials"][arm].append(_trial(arm, case, seconds, cell["cnf"][arm]))
        if progress:
            print(f"repetition {repetition + 1}/{repetitions} done", file=sys.stderr, flush=True)
    return {
        "name": NAME,
        "schema_version": SCHEMA_VERSION,
        "configuration": {"repetitions": repetitions, "seconds": seconds, "seed": seed,
                          "sources": list(sources), "only": None if only is None else sorted(only),
                          "arms": list(ARMS), "warmup": 1, "partition": "development"},
        "environment": machine(),
        "receipt": receipt(),
        "started_at": started_at,
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "peak_rss_kib": {"start": rss_start, "end": _peak_rss_kib()},
        "cases": list(cells.values()),
    }


# --- decision ------------------------------------------------------------------------------

def _decided(trial: dict) -> bool:
    return trial["outcome"] in ("equivalent", "different")


def median_seconds(trials: list[dict], budget: float) -> float:
    """Median wall time, an undecided trial counted at no less than the trial budget."""
    if not trials:
        raise ValueError("no trials")
    return statistics.median(t["seconds"] if _decided(t) else max(t["seconds"], budget)
                             for t in trials)


def _geomean(values: list[float]) -> float:
    return math.exp(statistics.fmean(math.log(value) for value in values))


def decision(record: dict) -> dict:
    """The predeclared S4 rule applied to a record (see the module docstring)."""
    budget = record["configuration"]["seconds"]
    medians = {cell["id"]: {arm: median_seconds(cell["trials"][arm], budget) for arm in ARMS}
               for cell in record["cases"]}
    if not medians:
        raise ValueError("the record holds no case")
    aa = {name: m[AA] / m[BASELINE] for name, m in medians.items()}
    worst_aa = max(aa.values())
    threshold = max(SLOWER_FLOOR, worst_aa)
    arms = {}
    for arm in PARITY_ARMS:
        ratios = {name: m[arm] / m[BASELINE] for name, m in medians.items()}
        gain = _geomean([1.0 / ratio for ratio in ratios.values()])
        slower = sorted(name for name, ratio in ratios.items() if ratio > threshold)
        arms[arm] = {
            "geomean_gain": gain,
            "median_ratio": statistics.median(ratios.values()),
            "max_ratio": max(ratios.values()),
            "slower": slower,
            "undecided_trials": sum(not _decided(t) for cell in record["cases"]
                                    for t in cell["trials"][arm]),
            "meets_rule": gain >= GAIN_THRESHOLD and not slower,
        }
    configuration = record["configuration"]
    complete = (configuration["repetitions"] >= DEFAULT_REPETITIONS
                and len(medians) == DECLARED_CASES and configuration.get("only") is None)
    return {"cases": len(medians), "repetitions": configuration["repetitions"],
            "complete": complete, "aa_ratios": aa, "aa_worst_ratio": worst_aa,
            "slower_threshold": threshold, "gain_threshold": GAIN_THRESHOLD,
            "baseline_undecided_trials": sum(not _decided(t) for cell in record["cases"]
                                             for t in cell["trials"][BASELINE]),
            "arms": arms}


# --- report --------------------------------------------------------------------------------

def _ms(value: float) -> str:
    return f"{value * 1e3:.3g}"


def _table(header: list[str], rows: list[list[str]], numeric_from: int) -> list[str]:
    lines = ["| " + " | ".join(header) + " |",
             "| " + " | ".join(["---"] * numeric_from
                              + ["---:"] * (len(header) - numeric_from)) + " |"]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return lines


def size_table(record: dict) -> str:
    """CNF variables / clauses per arm (``default_aa`` emits the default CNF and is omitted)."""
    header = ["case", "expected", "default", "parity_whole", "parity_nearest",
              "whole AND/XOR", "nearest AND/XOR"]
    rows = []
    for cell in record["cases"]:
        cnf = cell["cnf"]
        rows.append([f"`{cell['id']}`", cell["expected"],
                     *(f"{cnf[arm]['variables']} / {cnf[arm]['clauses']}"
                       for arm in (BASELINE, *PARITY_ARMS)),
                     *(f"{cnf[arm]['and_variables']} / {cnf[arm]['xor_variables']}"
                       for arm in PARITY_ARMS)])
    return "\n".join(_table(header, rows, 2))


def time_table(record: dict) -> str:
    """Median ms of ``default`` and the paired median ratios of every other arm to it."""
    budget = record["configuration"]["seconds"]
    header = ["case", "default ms", "A/A ratio", "whole ratio", "nearest ratio", "undecided"]
    rows = []
    for cell in record["cases"]:
        medians = {arm: median_seconds(cell["trials"][arm], budget) for arm in ARMS}
        undecided = sum(not _decided(t) for arm in ARMS for t in cell["trials"][arm])
        total = sum(len(cell["trials"][arm]) for arm in ARMS)
        rows.append([f"`{cell['id']}`", _ms(medians[BASELINE]),
                     *(f"{medians[arm] / medians[BASELINE]:.3f}" for arm in (AA, *PARITY_ARMS)),
                     f"{undecided}/{total}"])
    return "\n".join(_table(header, rows, 1))


def decision_text(record: dict) -> str:
    result = decision(record)
    status = ("complete run" if result["complete"] else
              "SMOKE RUN: fewer repetitions or cases than declared, not a result")
    heading = (f"Decision ({status}; {result['cases']} cases, {result['repetitions']} "
               f"repetition(s)):")
    bounds = (f"- worst A/A ratio {result['aa_worst_ratio']:.3f}; a case is slower above "
              f"{result['slower_threshold']:.3f}; gain threshold {GAIN_THRESHOLD}.")
    lines = [heading, "", bounds]
    for arm, values in result["arms"].items():
        verdict = "meets" if values["meets_rule"] else "does not meet"
        slower = ", ".join(f"`{name}`" for name in values["slower"]) or "none"
        lines.append(f"- `{arm}`: geometric-mean gain {values['geomean_gain']:.3f}, median "
                     f"ratio {values['median_ratio']:.3f}, max ratio {values['max_ratio']:.3f}, "
                     f"undecided trials {values['undecided_trials']}; slower: {slower}; "
                     f"{verdict} the rule.")
    return "\n".join(lines)


def report(record: dict) -> str:
    """Markdown: provenance, CNF sizes, paired medians and the decision."""
    configuration, environment = record["configuration"], record["environment"]
    receipt_ = record["receipt"]
    provenance = (f"Record `{record['name']}`: commit `{receipt_.get('git_commit')}` "
                  f"(dirty: {receipt_.get('git_dirty')}), python-sat "
                  f"{receipt_.get('python_sat')}, Python {environment.get('python_version')}, "
                  f"{environment.get('cpu_model')}, {configuration['repetitions']} "
                  f"repetition(s), {configuration['seconds']} s per trial, seed "
                  f"{configuration['seed']}, {record['started_at']} to "
                  f"{record['finished_at']}.")
    lines = [provenance, "",
             "### CNF variables / clauses", "", size_table(record), "",
             "### Median wall time (paired ratios to `default`)", "", time_table(record), "",
             decision_text(record), ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None, *, out: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repetitions", type=int, default=DEFAULT_REPETITIONS)
    parser.add_argument("--seconds", type=float, default=DEFAULT_SECONDS,
                        help="per-trial budget")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--sources", nargs="+", choices=SOURCES, default=list(SOURCES))
    parser.add_argument("--only", nargs="+", help="case identifiers (a subset is a smoke run)")
    parser.add_argument("--output", type=Path, help="write the JSON record here")
    parser.add_argument("--report", type=Path, help="print the tables of a recorded run")
    parser.add_argument("--list", action="store_true", help="list the declared cases")
    args = parser.parse_args(argv)
    if args.report is not None:
        out(report(json.loads(args.report.read_text("utf-8"))))
        return 0
    if args.list:
        for case in cases(tuple(args.sources)):
            out(f"{case['id']}\t{case['family']}\t{case['expected']}")
        return 0
    if args.repetitions < 1 or args.seconds <= 0:
        parser.error("repetitions and seconds must be positive")
    record = run(repetitions=args.repetitions, seconds=args.seconds, seed=args.seed,
                 sources=tuple(args.sources),
                 only=None if args.only is None else tuple(args.only))
    if args.output is not None:
        args.output.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n", "utf-8")
    out(report(record))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
