"""Time the untrusted DRUP-to-LRAT elaborators on one fixed Glucose trace per formula.

Each declared UNSAT formula (miters of equivalent circuit pairs from ``symq.generators``, of
growing size, and pigeonhole formulas) is solved once with Glucose 4 proof logging. The same raw
DRUP trace is then elaborated by every requested method, in an order shuffled per repetition with
a fixed seed, and every elaborated trace is checked by the unchanged ``lrat_rup`` kernel. Solving
is not repeated, so method timings are paired on identical input.

    python -m benchmarks.lrat_elaboration --output lrat-elaboration.json --repetitions 15

A method that exceeds its limits on a case is recorded as ``inconclusive`` and not run again on
that case; such cells are reported apart and never enter a median or a ratio. This harness makes
no performance claim by itself: a claim needs repetitions on a quiet machine and the paired
distributions it writes, not one run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import resource
import statistics
import sys
import time
from pathlib import Path

from symq.labs import lrat_export, lrat_rup

from .environment import machine, receipt

ROOT = Path(__file__).resolve().parents[1]
SEED = 20261129
METHODS = {
    "scan": {"method": "scan"},
    "watched_untrimmed": {"method": "watched", "trim": False},
    "watched": {"method": "watched"},
}
CASES = (
    ("php", 4), ("php", 5), ("php", 6),
    ("adder", 4), ("adder", 8), ("adder", 12), ("adder", 16),
    ("random_mcx", 6), ("random_mcx", 8), ("random_mcx", 10), ("random_mcx", 12),
)
"""(family, size). ``adder``: a Cuccaro adder of that many bits against a variant built only
from sound rewrites; ``random_mcx``: a seeded random X/MCX circuit of that width (4 gates per
wire, at most 3 controls) against such a variant; ``php``: pigeonhole with that many holes."""
SMOKE = ("php4", "php5", "adder4", "adder8", "random_mcx6", "random_mcx8")


def dimacs(variables: int, clauses) -> str:
    return f"p cnf {variables} {len(clauses)}\n" + "".join(
        " ".join(map(str, clause)) + " 0\n" for clause in clauses)


def build(family: str, size: int) -> tuple[str, dict]:
    from symq.generators import equivalent_variant, random_circuit
    from symq.generators.arithmetic import cuccaro_adder
    from symq.labs.miter_cnf import export_classical_miter_cnf

    if family == "php":
        from pysat.examples.genhard import PHP

        formula = PHP(nof_holes=size)
        return dimacs(formula.nv, formula.clauses), {
            "source": f"pysat.examples.genhard.PHP(nof_holes={size})"}
    rng = random.Random(SEED + size)
    if family == "adder":
        left = cuccaro_adder(size)
        steps = 5 * size
    elif family == "random_mcx":
        left = random_circuit(size, 4 * size, rng, max_controls=3)
        steps = 5 * size
    else:
        raise ValueError(family)
    right = equivalent_variant(left, rng, steps=steps)
    miter = export_classical_miter_cnf(left, right)
    return miter.dimacs, {
        "source": f"{family}({size}) against equivalent_variant(steps={steps}); "
                  f"rng = random.Random({SEED} + {size})",
        "source_sha256": miter.source_sha256, "left_gates": len(left.gates),
        "right_gates": len(right.gates)}


def solve(cnf: str, limits: lrat_rup.Limits | None = None) -> tuple[bool, list[str], float]:
    from pysat.solvers import Glucose4

    bounds = lrat_rup.Limits(max_seconds=600) if limits is None else limits
    _, clauses = lrat_rup.parse_dimacs(cnf, lrat_rup.Meter(bounds))
    solver = Glucose4(with_proof=True)
    try:
        for clause in clauses:
            solver.add_clause(clause)
        started = time.perf_counter()
        answer = solver.solve()
        seconds = time.perf_counter() - started
        return answer is False, (solver.get_proof() if answer is False else []), seconds
    finally:
        solver.delete()


def peak_rss() -> int:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


def trial(case: dict, method: str, repetition: int, limits: lrat_rup.Limits) -> dict:
    row = {"case": case["id"], "method": method, "repetition": repetition}
    started, cpu = time.perf_counter(), time.process_time()
    try:
        report = lrat_export.elaborate_drup_report(case["cnf"], case["drup"], limits=limits,
                                                   **METHODS[method])
    except lrat_rup.ProofLimit as error:
        row.update(status="inconclusive", reason=str(error),
                   elaboration_seconds=time.perf_counter() - started)
        return row
    except (lrat_export.NonRupProof, lrat_rup.InvalidProof) as error:
        row.update(status="refused", reason=f"{type(error).__name__}: {error}")
        return row
    row.update(elaboration_seconds=time.perf_counter() - started,
               elaboration_cpu_seconds=time.process_time() - cpu)
    started = time.perf_counter()
    checked = lrat_rup.check_lrat(case["cnf"], report["lrat"],
                                  expected_cnf_sha256=case["cnf_sha256"], limits=limits)
    row.update(
        check_seconds=time.perf_counter() - started, kernel_status=checked["status"],
        status=("ok" if checked["status"] == "verified_unsat" else
                "inconclusive" if checked["status"] == "inconclusive" else "kernel_rejected"),
        steps=checked["steps"], kernel_visits=checked["visits"], bytes=report["bytes"],
        lrat_sha256=hashlib.sha256(report["lrat"].encode("ascii")).hexdigest(),
        elaboration_visits=report["visits"], process_peak_rss_bytes=peak_rss(),
        counters={key: value for key, value in report.items()
                  if key not in ("lrat", "bytes", "visits", "method", "trimmed")})
    if checked["status"] != "verified_unsat":
        row["reason"] = checked.get("reason")
    return row


def summarize(cases: list[dict], trials: list[dict], methods: list[str]) -> list[dict]:
    rows = []
    for case in cases:
        cells = {}
        for method in methods:
            own = [t for t in trials if t["case"] == case["id"] and t["method"] == method]
            ok = [t for t in own if t["status"] == "ok"]
            cell = {"case": case["id"], "method": method, "trials": len(own), "ok": len(ok),
                    "statuses": sorted({t["status"] for t in own})}
            if ok and len(ok) == len(own):
                times = [t["elaboration_seconds"] for t in ok]
                cell.update(median_elaboration_seconds=statistics.median(times),
                            min_elaboration_seconds=min(times), max_elaboration_seconds=max(times),
                            median_check_seconds=statistics.median(t["check_seconds"] for t in ok),
                            steps=ok[0]["steps"], bytes=ok[0]["bytes"],
                            deterministic=len({t["lrat_sha256"] for t in ok}) == 1)
            cells[method] = cell
            rows.append(cell)
        if "scan" in cells and "median_elaboration_seconds" in cells["scan"]:
            for method in methods:
                if method == "scan" or "median_elaboration_seconds" not in cells[method]:
                    continue
                paired = [b["elaboration_seconds"] / a["elaboration_seconds"]
                          for a in trials for b in trials
                          if a["case"] == b["case"] == case["id"] and a["method"] == "scan"
                          and b["method"] == method and a["repetition"] == b["repetition"]]
                cells[method]["paired_ratio_to_scan"] = {
                    "median": statistics.median(paired), "min": min(paired), "max": max(paired),
                    "pairs": len(paired)}
    return rows


STOP_RULE = {"miter_median_ratio_max": 0.5}
"""The roadmap's predeclared rule for lot C1: at least a 2x median reduction of elaboration time
(``watched`` against ``scan``) on the miter proof cases, every trace still checked by the kernel."""
MITER_FAMILIES = ("adder", "random_mcx")


def _family(case_id: str) -> str:
    return case_id.rstrip("0123456789")


def _cell(record: dict, case: str, method: str) -> dict:
    return next((row for row in record["summary"]
                 if row["case"] == case and row["method"] == method), {})


def _ratio(record: dict, case: str) -> float | None:
    ratio = _cell(record, case, "watched").get("paired_ratio_to_scan")
    return None if ratio is None else ratio["median"]


def table(record: dict) -> str:
    """Per case: formula size, trace size, medians per method and the paired ratio to ``scan``."""
    lines = [("| case | CNF vars/clauses | DRUP additions/deletions | scan ms | watched untrimmed ms "
              "| watched ms | watched/scan ratio, median (min–max) | LRAT steps scan → watched "
              "| kernel check ms scan → watched |"),
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]

    def ms(row: dict, key: str) -> str:
        value = row.get(key)
        return "—" if value is None else f"{value * 1e3:.3g}"

    for case in record["cases"]:
        scan, untrimmed, watched = (_cell(record, case["id"], method)
                                    for method in ("scan", "watched_untrimmed", "watched"))
        if not (scan and watched):
            continue
        ratio = watched.get("paired_ratio_to_scan")
        ratio_text = ("—" if ratio is None else
                      f"{ratio['median']:.4f} ({ratio['min']:.4f}–{ratio['max']:.4f})")
        lines.append(
            f"| `{case['id']}` | {case['variables']}/{case['clauses']} | "
            f"{case['drup_additions']}/{case['drup_deletions']} | {ms(scan, 'median_elaboration_seconds')} | "
            f"{ms(untrimmed, 'median_elaboration_seconds')} | {ms(watched, 'median_elaboration_seconds')} | "
            f"{ratio_text} | {scan.get('steps', '—')} → {watched.get('steps', '—')} | "
            f"{ms(scan, 'median_check_seconds')} → {ms(watched, 'median_check_seconds')} |")
    return "\n".join(lines)


def evidence(record: dict) -> str:
    """The summary block of the evidence page and the stop-rule reading (checked by the tests)."""
    statuses = sorted({t["status"] for t in record["trials"]})
    kernel = sorted({str(t.get("kernel_status", "not run")) for t in record["trials"]})
    deterministic = all(row.get("deterministic", False) for row in record["summary"])
    lines = [(f"- {len(record['trials'])} trials over {len(record['cases'])} formulas and "
              f"{len(record['methods'])} methods; trial statuses: {', '.join(statuses)}; kernel "
              f"verdicts: {', '.join(kernel)}; every method emitted the same trace on every "
              f"repetition: {'yes' if deterministic else 'no'}.")]
    for label, families in (("miter cases", MITER_FAMILIES), ("pigeonhole cases", ("php",))):
        cases = [c["id"] for c in record["cases"] if _family(c["id"]) in families]
        ratios = [r for r in (_ratio(record, case) for case in cases) if r is not None]
        steps = [_cell(record, case, "watched")["steps"] / _cell(record, case, "scan")["steps"]
                 for case in cases if _cell(record, case, "watched").get("steps")
                 and _cell(record, case, "scan").get("steps")]
        missing = len(cases) - len(ratios)
        if not ratios:
            lines.append(f"- {label} ({len(cases)}): no case has a paired watched/scan ratio.")
            continue
        lines.append(f"- {label} ({len(cases)}): median watched/scan elaboration ratio "
                     f"{statistics.median(ratios):.4f}, worst case {max(ratios):.4f}, best "
                     f"{min(ratios):.4f}"
                     + (f"; trimmed trace length {min(steps):.2f}–{max(steps):.2f} of scan's"
                        if steps else "")
                     + (f"; {missing} case(s) without a complete pair" if missing else "") + ".")
    miter_cases = [c["id"] for c in record["cases"] if _family(c["id"]) in MITER_FAMILIES]
    miter = [r for r in (_ratio(record, case) for case in miter_cases) if r is not None]
    adopt = (bool(miter) and len(miter) == len(miter_cases)
             and statistics.median(miter) <= STOP_RULE["miter_median_ratio_max"]
             and statuses == ["ok"] and kernel == ["verified_unsat"])
    lines.append(f"- stop rule (median ratio ≤ {STOP_RULE['miter_median_ratio_max']} on the "
                 f"miter cases, every trace accepted by the kernel): "
                 f"{'met' if adopt else 'not met'}.")
    return "\n".join(lines)


def load_record(path: Path) -> dict:
    return json.loads(path.read_text("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--report", type=Path,
                        help="print the evidence summary and table of a recorded run and exit")
    parser.add_argument("--repetitions", type=int, default=15)
    parser.add_argument("--methods", nargs="+", choices=sorted(METHODS), default=list(METHODS))
    parser.add_argument("--cases", nargs="+", help="case ids (default: every declared case)")
    parser.add_argument("--smoke", action="store_true", help=f"only {', '.join(SMOKE)}")
    parser.add_argument("--max-seconds", type=float, default=120.0,
                        help="per-call elaboration and check deadline")
    args = parser.parse_args()
    if args.report is not None:
        record = load_record(args.report)
        print(evidence(record))
        print()
        print(table(record))
        return
    if args.output is None:
        parser.error("--output is required unless --report is given")
    if not 1 <= args.repetitions <= 100:
        parser.error("repetitions must be between 1 and 100")
    declared = {f"{family}{size}": (family, size) for family, size in CASES}
    chosen = args.cases or (list(SMOKE) if args.smoke else list(declared))
    unknown = sorted(set(chosen) - set(declared))
    if unknown:
        parser.error(f"unknown cases: {unknown}")
    limits = lrat_rup.Limits(max_bytes=400_000_000, max_variables=1_000_000,
                             max_clauses=10_000_000, max_steps=10_000_000,
                             max_visits=50_000_000_000, max_seconds=args.max_seconds)
    started = time.perf_counter()
    cases, failures = [], []
    for case_id in chosen:
        cnf, provenance = build(*declared[case_id])
        unsat, drup, seconds = solve(cnf, limits)
        if not unsat:
            failures.append({"case": case_id, "reason": "formula was not refuted by Glucose"})
            continue
        variables, clauses = lrat_rup.parse_dimacs(cnf, lrat_rup.Meter(limits))
        cases.append({"id": case_id, "cnf": cnf, "drup": drup, **provenance,
                      "cnf_sha256": hashlib.sha256(cnf.encode("ascii")).hexdigest(),
                      "variables": variables, "clauses": len(clauses),
                      "drup_lines": len(drup),
                      "drup_additions": sum(not line.startswith("d") for line in drup),
                      "drup_deletions": sum(line.startswith("d") for line in drup),
                      "drup_bytes": sum(map(len, drup)), "solve_seconds": seconds})
    order = [(case, method, repetition) for repetition in range(args.repetitions)
             for case in cases for method in args.methods]
    rng = random.Random(SEED)
    trials, stopped = [], set()
    for repetition in range(args.repetitions):
        batch = [item for item in order if item[2] == repetition]
        rng.shuffle(batch)
        for case, method, _ in batch:
            if (case["id"], method) in stopped:
                continue
            row = trial(case, method, repetition, limits)
            trials.append(row)
            if row["status"] != "ok":
                stopped.add((case["id"], method))
    record = {
        "schema_version": 1, "kind": "symq_lrat_elaboration_timing",
        "scope": "untrusted producer timing on development formulas; every trace is checked by "
                 "the unchanged lrat_rup kernel; no holdout and no performance claim by itself",
        "provenance": "formulas generated from symq.generators and python-sat's PHP generator; "
                      "repository MIT license",
        "timing": "one Glucose trace per formula, reused by every method; per repetition the "
                  "(formula, method) order is shuffled with the fixed seed; warm process",
        "memory": "cumulative process peak RSS, including imports and earlier trials",
        "seed": SEED, "repetitions": args.repetitions, "methods": args.methods,
        "limits": {key: getattr(limits, key) for key in (
            "max_bytes", "max_variables", "max_clauses", "max_steps", "max_visits",
            "max_seconds")},
        "machine": machine(), "software": receipt(),
        "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "module_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                          for name in ("src/symq/labs/lrat_export.py",
                                       "src/symq/labs/lrat_rup.py")},
        "cases": [{key: value for key, value in case.items() if key not in ("cnf", "drup")}
                  for case in cases],
        "failures": failures, "trials": trials,
        "summary": summarize(cases, trials, args.methods),
        "not_ok": [t for t in trials if t["status"] != "ok"],
        "seconds": time.perf_counter() - started,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for row in record["summary"]:
        print(json.dumps({key: row.get(key) for key in (
            "case", "method", "ok", "statuses", "steps", "median_elaboration_seconds",
            "median_check_seconds", "paired_ratio_to_scan")}, sort_keys=True))
    if any(t["status"] in ("kernel_rejected", "refused") for t in trials) or failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
