"""Paired, interleaved measurement of the opt-in SAT encoder canonicalizations (plan lot S2).

    python -m benchmarks.encoder_options --output encoder-options.json      # 15 repetitions
    python -m benchmarks.encoder_options --repetitions 1 --output smoke.json  # smoke run
    python -m benchmarks.encoder_options --list

For every declared case, each of the eight switch combinations of
``symq.labs.canonical_encoding`` is an *arm*, and the unmodified ``check_sat_equivalence`` is a
ninth arm, ``reference``. An arm records the size of its closed CNF (deterministic, computed once
and checked against every decided trial) and, per repetition, the encode, solve, replay and
total seconds. Every repetition runs the cases in an order, and the arms of a case in an order,
drawn from one seeded generator, so drift and warm-up fall on every arm alike. Ratios are
paired by repetition against the all-off arm (``default``), whose CNF is exactly the reference
one. A decided verdict that disagrees with the reference verdict, or with a declared
expectation, aborts the run.

Cases: generated families (Cuccaro adders, MCX cascades, random MCX lists with permuted
controls, clean-ancilla MCX ladders, GF(2^n) multipliers), the supported circuits of the
``dev`` split of ``benchmarks/corpus/qcec`` paired exactly as ``benchmarks.quick`` pairs them,
and the classical cases of ``benchmarks/comparative_manifest.json`` (development partition,
pin-checked by ``benchmarks.comparative.load_manifest``). No holdout or extension circuit is read.
Cases declared slow (the GF(2^8) multipliers and the two largest random MCX lists) run only with
``--include-slow``. A trial that reaches ``--timeout`` is recorded as ``inconclusive``, counted
per arm, and enters no ratio: a paired ratio needs both arms decided in the same repetition.

Memory: one extra, untimed run per case and arm under ``tracemalloc`` records the peak Python
allocation of the call (the solver's native memory is not traced); the process peak RSS is
recorded at the start and the end. Nothing here is a performance claim: a claim needs the full
repetitions on a quiet machine and the stop rule of the plan, decided by the maintainer.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
import sys
import time
import tracemalloc
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from symq import Budget, Circuit
from symq.circuit import Gate
from symq.labs.canonical_encoding import (
    ALL_OPTIONS,
    miter_size,
    timed_check_options_equivalence,
)
from symq.sat import Contract, check_sat_equivalence

try:  # ``python -m benchmarks.encoder_options``
    from .environment import machine, receipt
    from .quick import _pair as quick_pair
    from .quick import circuits as quick_circuits
except ImportError:  # executed as a script
    from environment import machine, receipt
    from quick import _pair as quick_pair
    from quick import circuits as quick_circuits

SCHEMA_VERSION = 1
DEFAULT_REPETITIONS = 15
DEFAULT_SEED = 2026112902
DEFAULT_TIMEOUT = 60.0
OPTIONS = {options.label: options for options in ALL_OPTIONS}
ARMS = ("reference", *OPTIONS)
"""``reference`` is ``check_sat_equivalence``; the others are option labels, ``default`` first."""


@dataclass(frozen=True)
class Case:
    """One declared pair. ``expected`` is ``None`` when only the reference verdict decides."""

    id: str
    family: str
    build: Callable[[], tuple[Circuit, Circuit, Contract, dict]]
    expected: str | None
    slow: bool = False


# --- generated families --------------------------------------------------------------------

def _seeded(case_id: str) -> random.Random:
    return random.Random(zlib.crc32(case_id.encode()))


def _adder(n: int, scenario: str, case_id: str):
    from symq.generators import equivalent_variant, mutate
    from symq.generators.arithmetic import cuccaro_adder

    left = cuccaro_adder(n)
    rng = _seeded(case_id)
    provenance = {"generator": "symq.generators.arithmetic.cuccaro_adder", "n": n}
    if scenario == "variant":
        return left, equivalent_variant(left, rng, steps=len(left.gates)), Contract(), provenance
    if scenario == "insert":
        right, _ = mutate(left, rng, kind="insert")
        return left, right, Contract(), provenance
    # carry0: gates controlled by the carry-in, which the adder requires to be 0, never fire.
    right = equivalent_variant(left, rng, steps=len(left.gates) // 2)
    b0, a0, z = 1, n + 1, 2 * n + 1
    right.gates[0:0] = [Gate("ccx", (0, a0, z)), Gate("mcx", (0, b0, a0, n, z))]
    return left, right, Contract(input_constants={0: 0}, restored_wires=(0,)), provenance


def _cascade(n: int, scenario: str):
    left = Circuit(n)
    for index in range(1, n):
        left.mcx(*range(index), index)
    gates = [Gate(gate.name, (*reversed(gate.qubits[:-1]), gate.qubits[-1]))
             for gate in left.gates]
    if scenario == "drop-control":
        middle = gates[n // 2]
        gates[n // 2] = Gate("mcx", (*middle.qubits[1:-1], middle.qubits[-1]))
    return left, Circuit(n, gates), Contract(), {"generator": "MCX cascade mcx(0..i-1, i)", "n": n}


def _random_mcx(width: int, count: int, scenario: str, case_id: str):
    from symq.generators import equivalent_variant

    rng = _seeded(case_id)
    left = Circuit(width)
    for _ in range(count):
        qubits = rng.sample(range(width), rng.randint(3, 6) + 1)
        left.mcx(*qubits)
    right = equivalent_variant(left, rng, steps=count // 2, max_controls=6)
    gates = []
    for gate in right.gates:
        controls = list(gate.qubits[:-1])
        rng.shuffle(controls)
        gates.append(Gate(gate.name, (*controls, gate.qubits[-1])))
    if scenario == "retarget":
        index = rng.randrange(len(gates))
        qubits = list(gates[index].qubits)
        qubits[-1] = next(wire for wire in range(width) if wire not in qubits)
        # The variant's inserted pairs include bare X gates: keep the gate's own name.
        gates[index] = Gate(gates[index].name, tuple(qubits))
    return left, Circuit(width, gates), Contract(), {
        "generator": "random MCX with 3..6 controls, sound variant with permuted controls",
        "width": width, "gates": count}


def _ladder(k: int, scenario: str):
    width = 2 * k - 1
    direct = Circuit(width).mcx(*range(k + 1))
    chain = Circuit(width)
    ancillas = list(range(k + 1, width))
    steps = [(0, 1, ancillas[0])] + [(i + 2, ancillas[i], ancillas[i + 1]) for i in range(k - 3)]
    for step in steps:
        chain.ccx(*step)
    chain.ccx(k - 1, ancillas[-1], k)
    for step in reversed(steps):
        chain.ccx(*step)
    if scenario == "missing-uncompute":
        chain = Circuit(width, chain.gates[:-1])
    contract = Contract(input_constants=dict.fromkeys(ancillas, 0),
                        observed_outputs=tuple(range(k + 1)), restored_wires=tuple(ancillas))
    return direct, chain, contract, {"generator": "MCX vs Toffoli V-chain, clean ancillas", "k": k}


def _gf2n(n: int, scenario: str):
    from symq.generators import gf2n

    left = gf2n.multiplier(n, "schoolbook")
    right = gf2n.multiplier(n, "karatsuba")
    if scenario == "flip":
        right.x(2 * n)
    return left, right, Contract(), {"generator": "symq.generators.gf2n.multiplier",
                                     "n": n, "methods": ["schoolbook", "karatsuba"]}


def _generated() -> list[Case]:
    cases = []
    for n in (8, 16, 32):
        for scenario, expected in (("variant", "equivalent"), ("insert", None),
                                   ("carry0", "equivalent")):
            case_id = f"adder-cuccaro-{n}-{scenario}"
            cases.append(Case(case_id, "adder",
                              lambda n=n, s=scenario, i=case_id: _adder(n, s, i), expected))
    for n in (12, 24):
        for scenario, expected in (("reversed-controls", "equivalent"),
                                   ("drop-control", "different")):
            cases.append(Case(f"mcx-cascade-{n}-{scenario}", "mcx-cascade",
                              lambda n=n, s=scenario: _cascade(n, s), expected))
    # The two larger sizes are declared slow: in the first smoke run (10 s per trial) the
    # equivalent 16x120 pair was undecided by the arms without sorted or k-ary ANDs, and the
    # 24x240 one by every arm.
    for width, count, slow in ((12, 60, False), (14, 80, False), (16, 120, True),
                               (24, 240, True)):
        for scenario, expected in (("permuted", "equivalent"), ("retarget", None)):
            case_id = f"mcx-random-{width}x{count}-{scenario}"
            cases.append(Case(case_id, "mcx-random",
                              lambda w=width, c=count, s=scenario, i=case_id:
                              _random_mcx(w, c, s, i), expected, slow=slow))
    for k in (8, 16, 32):
        for scenario, expected in (("clean", "equivalent"), ("missing-uncompute", "different")):
            cases.append(Case(f"mcx-ladder-{k}-{scenario}", "mcx-ladder",
                              lambda k=k, s=scenario: _ladder(k, s), expected))
    for n in (4, 6, 8):
        for scenario, expected in (("schoolbook-vs-karatsuba", "equivalent"),
                                   ("flip", "different")):
            cases.append(Case(f"gf2n-{n}-{scenario}", "gf2n",
                              lambda n=n, s=scenario: _gf2n(n, s), expected, slow=n >= 8))
    return cases


# --- corpus pairs --------------------------------------------------------------------------

def _qcec_dev() -> list[Case]:
    cases = []
    for name, circuit in quick_circuits("dev"):
        for workload, expected in (("equiv", "equivalent"), ("nonequiv", None)):
            def build(name=name, circuit=circuit, workload=workload):
                other, _ = quick_pair(name, circuit, workload)
                return circuit, other, Contract(), {
                    "corpus": "benchmarks/corpus/qcec", "split": "dev", "circuit": name,
                    "pairing": f"benchmarks.quick._pair(workload={workload!r})"}
            cases.append(Case(f"qcec-dev-{name}-{workload}", "qcec-dev", build, expected))
    return cases


def _comparative() -> list[Case]:
    try:
        from .comparative import load_manifest
        from .comparative_worker import build_case
    except ImportError:  # executed as a script
        from comparative import load_manifest
        from comparative_worker import build_case
    cases = []
    for case in load_manifest()["cases"]:
        if case["theorem"] != "classical":
            continue

        def build(case=case):
            left, right, provenance = build_case(case)
            return left, right, Contract(), {"manifest": "benchmarks/comparative_manifest.json",
                                             "case": case["id"], **provenance}
        cases.append(Case(f"comparative-{case['id']}", f"comparative-{case['family']}", build,
                          case["expected"]))
    return cases


def declared_cases(*, include_slow: bool = False) -> list[Case]:
    cases = _generated() + _qcec_dev() + _comparative()
    if len({case.id for case in cases}) != len(cases):
        raise ValueError("duplicate case id")
    return [case for case in cases if include_slow or not case.slow]


# --- measurement ---------------------------------------------------------------------------

def _contract_dict(contract: Contract) -> dict:
    if contract.assumption is not None:
        raise ValueError("benchmark contracts carry no assumption")
    return {"input_constants": {str(k): v for k, v in sorted(contract.input_constants.items())},
            "observed_outputs": None if contract.observed_outputs is None
            else list(contract.observed_outputs),
            "restored_wires": list(contract.restored_wires),
            "output_map": {str(k): v for k, v in sorted(contract.output_map.items())}}


def _digest(left: Circuit, right: Circuit, contract: Contract) -> str:
    document = {"left": left.to_dict(), "right": right.to_dict(),
                "contract": _contract_dict(contract)}
    return hashlib.sha256(json.dumps(document, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _call(arm: str, left: Circuit, right: Circuit, contract: Contract, timeout: float):
    budget = Budget(max_seconds=timeout)
    if arm == "reference":
        return check_sat_equivalence(left, right, contract, budget), None
    return timed_check_options_equivalence(left, right, contract, budget, options=OPTIONS[arm])


def _peak_rss_kib() -> int | None:
    try:
        import resource
    except ImportError:  # pragma: no cover - not POSIX
        return None
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def _sizes(left: Circuit, right: Circuit, contract: Contract) -> dict[str, tuple[int, int]]:
    sizes = {label: miter_size(left, right, contract, options=options)
             for label, options in OPTIONS.items()}
    sizes["reference"] = sizes["default"]
    return sizes


def _memory(arm: str, left: Circuit, right: Circuit, contract: Contract, timeout: float) -> int:
    tracemalloc.start()
    try:
        _call(arm, left, right, contract, timeout)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def run(cases: list[Case], *, repetitions: int, seed: int, timeout: float,
        memory: bool = True, progress: bool = False) -> dict:
    if repetitions < 1:
        raise ValueError("repetitions must be positive")
    started_utc = datetime.now(UTC).isoformat(timespec="seconds")
    rss_start = _peak_rss_kib()
    built = {}
    for case in cases:
        build_started = time.perf_counter()
        left, right, contract, provenance = case.build()
        built[case.id] = {"left": left, "right": right, "contract": contract,
                          "provenance": provenance,
                          "build_seconds": time.perf_counter() - build_started}
    rows = {(case.id, arm): {"case": case.id, "arm": arm, "samples": []}
            for case in cases for arm in ARMS}
    for case in cases:
        item = built[case.id]
        sizes = _sizes(item["left"], item["right"], item["contract"])
        for arm in ARMS:
            rows[case.id, arm]["variables"], rows[case.id, arm]["clauses"] = sizes[arm]
    from symq.sat.encoding import _solver_factory

    _solver_factory()  # the one-time solver probe and import fall before the timed loop
    rng = random.Random(seed)
    order = list(cases)
    for repetition in range(repetitions):
        rng.shuffle(order)
        for case in order:
            item = built[case.id]
            arms = list(ARMS)
            rng.shuffle(arms)
            for position, arm in enumerate(arms):
                before = time.perf_counter()
                verdict, phases = _call(arm, item["left"], item["right"], item["contract"],
                                        timeout)
                total = time.perf_counter() - before
                row = rows[case.id, arm]
                if verdict.outcome != "inconclusive" and (
                        (verdict.variables, verdict.clauses) != (row["variables"], row["clauses"])):
                    raise SystemExit(f"CNF size changed between runs: {case.id} {arm}")
                row["samples"].append({
                    "repetition": repetition, "position": position, "outcome": verdict.outcome,
                    "detail": verdict.detail, "solver": verdict.solver, "total_seconds": total,
                    "verdict_seconds": verdict.seconds,
                    "phases": None if phases is None else phases.to_dict()})
                if progress:
                    print(f"{repetition} {case.id:<44} {arm:<15} {verdict.outcome:<12} "
                          f"{total * 1000:10.2f} ms", file=sys.stderr, flush=True)
    records = []
    for case in cases:
        item = built[case.id]
        outcomes = {sample["outcome"] for arm in ARMS
                    for sample in rows[case.id, arm]["samples"]} - {"inconclusive"}
        if len(outcomes) > 1:
            raise SystemExit(f"wrong verdict: the arms disagree on {case.id}: {sorted(outcomes)}")
        decided = next(iter(outcomes), None)
        if case.expected is not None and decided not in (None, case.expected):
            raise SystemExit(f"wrong verdict: {case.id} expected {case.expected}, got {decided}")
        if memory:
            for arm in ARMS:
                rows[case.id, arm]["peak_python_bytes"] = _memory(
                    arm, item["left"], item["right"], item["contract"], timeout)
        left, right = item["left"], item["right"]
        records.append({
            "id": case.id, "family": case.family, "expected": case.expected, "verdict": decided,
            "input_sha256": _digest(left, right, item["contract"]),
            "width": left.width, "left_gates": len(left.gates), "right_gates": len(right.gates),
            "contract": _contract_dict(item["contract"]), "provenance": item["provenance"],
            "build_seconds": item["build_seconds"],
            "arms": [_summarize_row(rows[case.id, arm]) for arm in ARMS]})
        _pair_ratios(records[-1])
    return {
        "schema_version": SCHEMA_VERSION, "kind": "symq_encoder_options_bench",
        "plan": "docs/plans/2026-11-29-performance-roadmap.md, lot S2",
        "claim": "none: measurement record only; see the module docstring",
        "started_utc": started_utc,
        "finished_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "repetitions": repetitions, "seed": seed, "timeout_seconds": timeout,
        "arms": list(ARMS), "corpus_splits_read": ["qcec:dev", "comparative:development"],
        "environment": machine(), "receipt": receipt(),
        "peak_rss_kib": {"start": rss_start, "end": _peak_rss_kib()},
        "cases": records, "summary": summarize(records)}


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _summarize_row(row: dict) -> dict:
    decided = [s for s in row["samples"] if s["outcome"] != "inconclusive"]

    def phase(name: str) -> list[float]:
        return [s["phases"][name] for s in decided
                if s["phases"] is not None and s["phases"][name] is not None]

    totals = [s["total_seconds"] for s in decided]
    encode = phase("encode")
    shares = [s["phases"]["encode"] / s["total_seconds"] for s in decided
              if s["phases"] is not None and s["phases"]["encode"] is not None
              and s["total_seconds"] > 0]
    return {**row, "decided": len(decided), "inconclusive": len(row["samples"]) - len(decided),
            "median_total_seconds": _median(totals), "median_encode_seconds": _median(encode),
            "median_solve_seconds": _median(phase("solve")),
            "median_replay_seconds": _median(phase("replay")),
            "median_encode_share": _median(shares)}


def _pair_ratios(record: dict) -> None:
    """Per-repetition ratios ``arm / default`` of total seconds (paired, both decided)."""
    by_arm = {arm["arm"]: arm for arm in record["arms"]}
    base = {s["repetition"]: s["total_seconds"] for s in by_arm["default"]["samples"]
            if s["outcome"] != "inconclusive"}
    default_size = (by_arm["default"]["variables"], by_arm["default"]["clauses"])
    for arm in record["arms"]:
        ratios = [s["total_seconds"] / base[s["repetition"]] for s in arm["samples"]
                  if s["outcome"] != "inconclusive" and base.get(s["repetition"])]
        # Censored trials are counted, never dropped: an arm that is inconclusive where the
        # default decided is infinitely slower in that repetition.
        censored = [s for s in arm["samples"]
                    if s["outcome"] == "inconclusive" and base.get(s["repetition"])]
        ratios += [float("inf")] * len(censored)
        arm["censored_where_default_decided"] = len(censored)
        arm["paired_total_ratios"] = ratios
        arm["median_paired_ratio"] = _median(ratios)
        arm["variables_ratio"] = arm["variables"] / default_size[0]
        arm["clauses_ratio"] = arm["clauses"] / default_size[1]


def summarize(records: list[dict]) -> dict:
    """Per arm, across cases: the distribution of per-case median paired ratios and sizes.

    The plan's stop rule (median gain of at least 20 % end to end, no case more than 10 %
    slower) is evaluated as a reading aid only; the decision is the maintainer's.
    """
    summary = {}
    for arm in ARMS:
        medians, variables, clauses = [], [], []
        censored = 0
        for record in records:
            row = next(a for a in record["arms"] if a["arm"] == arm)
            if row["median_paired_ratio"] is not None:
                medians.append(row["median_paired_ratio"])
            censored += row.get("censored_where_default_decided", 0)
            variables.append(row["variables_ratio"])
            clauses.append(row["clauses_ratio"])
        summary[arm] = {
            "cases_with_ratio": len(medians),
            "median_of_case_median_ratios": _median(medians),
            "max_case_median_ratio": max(medians) if medians else None,
            "min_case_median_ratio": min(medians) if medians else None,
            "cases_slower_than_1.10": sum(ratio > 1.10 for ratio in medians),
            "cases_at_most_0.80": sum(ratio <= 0.80 for ratio in medians),
            "censored_where_default_decided": censored,
            "median_variables_ratio": _median(variables),
            "median_clauses_ratio": _median(clauses),
            "stop_rule_reading": None if not medians else (
                "meets" if (_median(medians) <= 0.80 and max(medians) <= 1.10
                            and censored == 0 and len(medians) == len(records))
                else "does not meet"),
        }
    return summary


def size_table(result: dict) -> str:
    labels = list(OPTIONS)
    lines = ["| case | " + " | ".join(labels) + " |",
             "| --- | " + " | ".join("---:" for _ in labels) + " |"]
    for record in result["cases"]:
        by_arm = {arm["arm"]: arm for arm in record["arms"]}
        cells = [f"{by_arm[label]['variables']}/{by_arm[label]['clauses']}" for label in labels]
        lines.append(f"| {record['id']} ({record['verdict']}) | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def time_table(result: dict) -> str:
    lines = [("| case | arm | median total ms | median encode ms | median solve ms | "
              "encode share | paired ratio |"),
             "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]

    def ms(value):
        return "-" if value is None else f"{value * 1000:.2f}"

    for record in result["cases"]:
        for arm in record["arms"]:
            share = arm["median_encode_share"]
            ratio = arm["median_paired_ratio"]
            lines.append(
                f"| {record['id']} | {arm['arm']} | {ms(arm['median_total_seconds'])} | "
                f"{ms(arm['median_encode_seconds'])} | {ms(arm['median_solve_seconds'])} | "
                f"{'-' if share is None else f'{share:.2f}'} | "
                f"{'-' if ratio is None else f'{ratio:.3f}'} |")
    return "\n".join(lines)


def derived(result: dict) -> tuple[list[dict], dict]:
    """Per-case ratios and the per-arm summary, recomputed from the recorded samples.

    The tables are derived from the samples rather than from a stored summary, so their content
    and row order do not depend on how the record was serialized.
    """
    import copy

    cases = copy.deepcopy(result["cases"])
    for record in cases:
        _pair_ratios(record)
    return cases, summarize(cases)


def _fmt(value: float | None) -> str:
    return "-" if value is None else f"{value:.3f}"


def decision_table(result: dict) -> str:
    """Per arm, the reading of the plan's stop rule across cases (regenerated by the tests)."""
    _, summary = derived(result)
    lines = [("| arm | cases | median of case ratios | min | max | cases > 1.10 | cases <= 0.80 "
              "| censored | median clauses ratio | stop rule |"),
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |"]
    for arm in ARMS:
        if arm == "default":
            continue
        row = summary[arm]
        lines.append(
            f"| {arm} | {row['cases_with_ratio']} | {_fmt(row['median_of_case_median_ratios'])} | "
            f"{_fmt(row['min_case_median_ratio'])} | {_fmt(row['max_case_median_ratio'])} | "
            f"{row['cases_slower_than_1.10']} | {row['cases_at_most_0.80']} | "
            f"{row['censored_where_default_decided']} | {_fmt(row['median_clauses_ratio'])} | "
            f"{row['stop_rule_reading'] or '-'} |")
    return "\n".join(lines)


def effects_table(result: dict, count: int = 3) -> str:
    """Per option arm, its ``count`` fastest and slowest cases (median paired ratio to default)."""
    cases, _ = derived(result)
    lines = ["| arm | fastest cases (ratio, clauses ratio) | slowest cases (ratio, clauses ratio) |",
             "| --- | --- | --- |"]
    for arm in ARMS:
        if arm in ("default", "reference"):
            continue
        rows = sorted((a["median_paired_ratio"], record["id"], a["clauses_ratio"])
                      for record in cases for a in record["arms"]
                      if a["arm"] == arm and a["median_paired_ratio"] is not None)

        def cell(items):
            return "; ".join(f"`{case}` {ratio:.3f} ({clauses:.2f})"
                             for ratio, case, clauses in items) or "-"

        fastest = rows[:count]
        slowest = rows[max(count, len(rows) - count):][::-1]  # never repeats a fastest case
        lines.append(f"| {arm} | {cell(fastest)} | {cell(slowest)} |")
    return "\n".join(lines)


def targeted_summary(result: dict, threshold: float = 0.9) -> str:
    """Per option arm, the distribution of case ratios over the cases it actually shrinks.

    A case is *targeted* by an arm when the arm's closed CNF has fewer than ``threshold`` times
    the default's clauses. The figures are a reading aid; the stop rule is read over all cases.
    """
    cases, _ = derived(result)
    lines = []
    for arm in ("kary", "sort", "fold"):
        rows = sorted((a["median_paired_ratio"], record["verdict"])
                      for record in cases for a in record["arms"]
                      if a["arm"] == arm and a["clauses_ratio"] < threshold
                      and a["median_paired_ratio"] is not None)
        if not rows:
            lines.append(f"- `{arm}`: no case with fewer than {threshold:.0%} of the clauses.")
            continue
        ratios = [ratio for ratio, _ in rows]
        best_verdict = rows[0][1]
        lines.append(f"- `{arm}`: {len(rows)} targeted cases, median ratio "
                     f"{statistics.median(ratios):.3f} (range {min(ratios):.3f}–{max(ratios):.3f}; "
                     f"the best case is {'an' if best_verdict[0] in 'aeiou' else 'a'} {best_verdict} pair).")
    return "\n".join(lines)


def write_record(path: Path, result: dict) -> None:
    """Write a record: sorted, compact and gzip-compressed for ``.gz`` (the published form),
    indented JSON otherwise."""
    import gzip

    if path.suffix == ".gz":
        text = json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n"
        path.write_bytes(gzip.compress(text.encode("utf-8"), mtime=0))
    else:
        path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


def load_record(path: Path) -> dict:
    """A recorded run, plain JSON or gzip-compressed (``.gz``)."""
    import gzip

    raw = path.read_bytes()
    if path.suffix == ".gz":
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repetitions", type=int, default=DEFAULT_REPETITIONS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help="seconds per trial; an expired trial is recorded as inconclusive")
    parser.add_argument("--case", action="append", default=[],
                        help="run only the cases whose id contains this text (repeatable)")
    parser.add_argument("--include-slow", action="store_true",
                        help="also run the cases declared slow (see --list)")
    parser.add_argument("--no-memory", action="store_true",
                        help="skip the untimed tracemalloc pass")
    parser.add_argument("--list", action="store_true", help="list the declared cases and exit")
    parser.add_argument("--progress", action="store_true")
    parser.add_argument("--times", action="store_true", help="also print the timing table")
    parser.add_argument("--output", help="write the JSON record here")
    parser.add_argument("--report", type=Path,
                        help="print the decision and effects tables of a recorded run and exit")
    args = parser.parse_args(argv)
    if args.report is not None:
        result = load_record(args.report)
        print(decision_table(result))
        print()
        print(effects_table(result))
        return 0
    cases = declared_cases(include_slow=args.include_slow)
    if args.case:
        cases = [case for case in cases if any(text in case.id for text in args.case)]
    if args.list:
        for case in cases:
            print(f"{case.id:<48} {case.family:<22} {case.expected or '(reference)'}"
                  f"{' slow' if case.slow else ''}")
        return 0
    if not cases:
        parser.error("no case selected")
    result = run(cases, repetitions=args.repetitions, seed=args.seed, timeout=args.timeout,
                 memory=not args.no_memory, progress=args.progress)
    print(size_table(result))
    if args.times:
        print()
        print(time_table(result))
    if args.output:
        write_record(Path(args.output), result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
