"""Proof overhead of the streaming Kraus SAT route: ``verify_stream``, proof export and check.

Three methods per case, timed in the same process: ``verify`` is
``anchored_stream.verify_stream(backend="sat")``, ``export`` is
``stream_proof_bundle.export_stream_proof`` (one fresh proof-logging solve, elaboration and
kernel check per solver query, then the solver-free consumer on its own bundle) and ``check``
is ``stream_proof_bundle.check_stream_proof`` alone, on a bundle exported once before the timed
trials (positive cases only).

    python -m benchmarks.stream_proofs --output stream-proofs.json            # 15 repetitions
    python -m benchmarks.stream_proofs --output smoke.json --repetitions 1
    python -m benchmarks.stream_proofs --report stream-proofs.json

Cases: the first ``--cohort`` programs of the independent loader cohort
(``tests/testkit/kraus_loader_cases.gen`` with ``random.Random(16400)``, the seed of
``tests/test_anchored_independent.py``) and ``benchmarks.anchored_stream.dense_case(n)`` for each
size, equivalent and mutant. All are synthetic development cases; there is no holdout. Per
repetition the (case, method) order is shuffled with a fixed seed.

The roadmap sets no stop rule for lot C2: this harness reports the proof overhead (paired
ratios to ``verify``, proof sizes, the share of queries the graph decides without a solver) and
every obligation the producer could not prove. A disagreement between ``export`` and
``verify`` fails the run. No performance claim follows from one run, or from these cases.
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

from symq.labs.anchored_stream import verify_stream
from symq.labs.stream_proof_bundle import check_stream_proof, export_stream_proof

from .anchored_stream import dense_case
from .environment import machine, receipt

ROOT = Path(__file__).resolve().parents[1]
SEED = 20261130
COHORT_SEED = 16400
SIZES = (8, 16, 32)
METHODS = ("verify", "export", "check")
EXPECTED = {"equivalent": "proved", "not_proved": "not_proved"}
"""The ``export`` status that agrees with each decisive ``verify_stream`` status."""


def cases(cohort: int, sizes) -> list[dict]:
    from tests.testkit.kraus_loader_cases import gen

    rng = random.Random(COHORT_SEED)
    found = []
    for index in range(cohort):
        src, spec = gen(rng)
        found.append({"id": f"cohort-{index:02d}", "family": "cohort", "source": src,
                      "contract": spec,
                      "provenance": f"tests.testkit.kraus_loader_cases.gen, program {index} of "
                                    f"random.Random({COHORT_SEED})"})
    for n in sizes:
        for mutant in (False, True):
            src, spec = dense_case(n, mutant)
            found.append({"id": f"dense-{n}{'-mutant' if mutant else ''}", "family": "dense",
                          "source": src, "contract": spec,
                          "provenance": f"benchmarks.anchored_stream.dense_case({n}, {mutant})"})
    return found


def peak_rss() -> int:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(rss if sys.platform == "darwin" else rss * 1024)


EXPORT_FIELDS = ("queries", "structural_queries", "solver_queries", "proved_queries",
                 "graph_nodes", "cnf_bytes", "lrat_bytes", "lrat_steps", "prover_seconds",
                 "check_seconds", "obligation", "prover_status", "query", "query_obligation",
                 "reason")


def trial(case: dict, method: str, repetition: int, max_seconds: float) -> dict:
    src, spec = case["source"], case["contract"]
    started = time.perf_counter()
    if method == "verify":
        result = verify_stream(src, spec, backend="sat", max_seconds=max_seconds)
    elif method == "export":
        result = export_stream_proof(src, spec, max_seconds=max_seconds)
    else:
        result = check_stream_proof(src, spec, case["bundle"],
                                    expected_source_sha256=case["source_sha256"],
                                    expected_contract_sha256=case["contract_sha256"],
                                    max_seconds=max_seconds)
    seconds = time.perf_counter() - started
    row = {"case": case["id"], "method": method, "repetition": repetition,
           "status": result["status"], "seconds": seconds, "process_peak_rss_bytes": peak_rss()}
    if method == "verify":
        row.update({key: result.get(key) for key in ("obligation", "sat_calls", "queries",
                                                     "graph_nodes", "cnf_clauses")})
    elif method == "export":
        row.update({key: result[key] for key in EXPORT_FIELDS if key in result})
        if result.get("bundle") is not None:
            row["bundle_sha256"] = hashlib.sha256(
                json.dumps(result["bundle"], sort_keys=True).encode()).hexdigest()
    else:
        row.update({key: result.get(key) for key in ("proved_queries", "checked_steps",
                                                     "reason")})
    return row


def _ratios(trials: list[dict], case: str, method: str) -> dict | None:
    base = {t["repetition"]: t["seconds"] for t in trials
            if t["case"] == case and t["method"] == "verify"}
    paired = [t["seconds"] / base[t["repetition"]] for t in trials
              if t["case"] == case and t["method"] == method and t["repetition"] in base]
    if not paired:
        return None
    return {"median": statistics.median(paired), "min": min(paired), "max": max(paired),
            "pairs": len(paired)}


def summarize(record_cases: list[dict], trials: list[dict]) -> list[dict]:
    rows = []
    for case in record_cases:
        own = [t for t in trials if t["case"] == case["id"]]
        row = {"case": case["id"], "family": case["family"]}
        for method in METHODS:
            mine = [t for t in own if t["method"] == method]
            if not mine:
                continue
            row[method] = {"statuses": sorted({t["status"] for t in mine}), "trials": len(mine),
                           "median_seconds": statistics.median(t["seconds"] for t in mine),
                           "min_seconds": min(t["seconds"] for t in mine),
                           "max_seconds": max(t["seconds"] for t in mine)}
            if method != "verify":
                row[method]["ratio_to_verify"] = _ratios(trials, case["id"], method)
        exports = [t for t in own if t["method"] == "export"]
        if exports:
            first = exports[0]
            row.update({key: first.get(key) for key in (
                "queries", "structural_queries", "solver_queries", "proved_queries",
                "cnf_bytes", "lrat_bytes", "lrat_steps")})
            row["deterministic_bundle"] = len({t.get("bundle_sha256") for t in exports}) == 1
        rows.append(row)
    return rows


def _distribution(values: list[float]) -> str:
    if not values:
        return "—"
    return (f"median {statistics.median(values):.3g}, min {min(values):.3g}, "
            f"max {max(values):.3g} ({len(values)} cases)")


def report(record: dict) -> str:
    """Markdown summary and per-case table of one recorded run (no stop rule for lot C2)."""
    trials, summary = record["trials"], record["summary"]
    statuses = {method: sorted({t["status"] for t in trials if t["method"] == method})
                for method in METHODS}
    positive = [row for row in summary if row.get("export", {}).get("statuses") == ["proved"]]
    negative = [row for row in summary if row.get("export", {}).get("statuses") == ["not_proved"]]

    def medians(rows, method):
        return [row[method]["ratio_to_verify"]["median"] for row in rows
                if row.get(method, {}).get("ratio_to_verify")]

    solver = sum(row.get("solver_queries") or 0 for row in positive)
    structural = sum(row.get("structural_queries") or 0 for row in positive)
    found = "; ".join(f"{method} {', '.join(names) or '—'}" for method, names in statuses.items())
    no_solver = sum(1 for row in positive if not row.get("solver_queries"))
    agreement = "yes" if not record["disagreements"] else "NO"
    lines = [
        (f"- {len(trials)} trials, {record['repetitions']} repetition(s), {len(summary)} cases "
         f"({len(positive)} proved, {len(negative)} refuted); statuses: {found}."),
        (f"- agreement of `export` with `verify_stream(backend='sat')`: {agreement} "
         f"({len(record['disagreements'])} disagreement(s)); obligations the producer could "
         f"not prove: {len(record['unsupported'])}."),
        (f"- proved cases: {solver} solver queries proved by LRAT, {structural} decided by the "
         f"graph alone; {no_solver} of {len(positive)} needed no solver query."),
        (f"- export/verify, per-case median ratio: proved cases "
         f"{_distribution(medians(positive, 'export'))}; refuted cases "
         f"{_distribution(medians(negative, 'export'))}."),
        (f"- check/verify, per-case median ratio (proved cases): "
         f"{_distribution(medians(positive, 'check'))}."),
        "- no stop rule (lot C2); a smoke run with one repetition is not a measurement.",
        "",
        ("| case | verify | export | queries: structural / proved | CNF bytes | LRAT bytes "
         "| verify ms | export ms | check ms | export/verify | check/verify |"),
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    def ms(row, method):
        cell = row.get(method)
        return "—" if cell is None else f"{cell['median_seconds'] * 1e3:.3g}"

    def ratio(row, method):
        cell = (row.get(method) or {}).get("ratio_to_verify")
        if not cell:
            return "—"
        if cell["pairs"] == 1:
            return f"{cell['median']:.3g}"
        return f"{cell['median']:.3g} ({cell['min']:.3g}–{cell['max']:.3g})"

    for row in summary:
        proved = row.get("proved_queries")
        counts = ("—" if row.get("queries") is None else
                  f"{row['queries']}: {row.get('structural_queries')} / "
                  f"{'—' if proved is None else proved}")
        lines.append(
            f"| `{row['case']}` | {', '.join(row['verify']['statuses'])} | "
            f"{', '.join(row['export']['statuses'])} | {counts} | "
            f"{row.get('cnf_bytes') if row.get('cnf_bytes') is not None else '—'} | "
            f"{row.get('lrat_bytes') if row.get('lrat_bytes') is not None else '—'} | "
            f"{ms(row, 'verify')} | {ms(row, 'export')} | {ms(row, 'check')} | "
            f"{ratio(row, 'export')} | {ratio(row, 'check')} |")
    return "\n".join(lines)


def run(repetitions: int = 15, cohort: int = 40, sizes=SIZES, max_seconds: float = 10.0) -> dict:
    if type(repetitions) is not int or not 1 <= repetitions <= 100:
        raise ValueError("repetitions must be between 1 and 100")
    started = time.perf_counter()
    chosen = cases(cohort, sizes)
    for case in chosen:  # one untimed export per case supplies the bundle that `check` reads
        exported = export_stream_proof(case["source"], case["contract"], max_seconds=max_seconds)
        case.update(source_sha256=exported.get("source_sha256"),
                    contract_sha256=exported.get("contract_sha256"), bundle=exported["bundle"])
    order = [(case, method) for case in chosen for method in METHODS
             if method != "check" or case["bundle"] is not None]
    rng = random.Random(SEED)
    trials = []
    for repetition in range(repetitions):
        batch = list(order)
        rng.shuffle(batch)
        for case, method in batch:
            trials.append(trial(case, method, repetition, max_seconds))
    disagreements, unsupported = [], []
    for case in chosen:
        own = [t for t in trials if t["case"] == case["id"]]
        verdicts = {t["status"] for t in own if t["method"] == "verify"}
        exports = {t["status"] for t in own if t["method"] == "export"}
        checks = {t["status"] for t in own if t["method"] == "check"}
        expected = {EXPECTED.get(status, status) for status in verdicts}
        if exports != expected or (checks and checks != {"proved"}):
            disagreements.append({"case": case["id"], "verify": sorted(verdicts),
                                  "export": sorted(exports), "check": sorted(checks)})
        unsupported += [{key: t.get(key) for key in ("case", "repetition", "status", "obligation",
                                                     "prover_status", "query",
                                                     "query_obligation", "reason")}
                        for t in own if t["method"] == "export"
                        and t["status"] not in ("proved", "not_proved")]
    public = [{"id": case["id"], "family": case["family"], "provenance": case["provenance"],
               "source_sha256": case["source_sha256"], "contract_sha256": case["contract_sha256"],
               "operations": len(case["source"]["ops"]), "width": case["contract"]["width"]}
              for case in chosen]
    return {
        "schema_version": 1, "kind": "symq_stream_proof_overhead",
        "scope": "synthetic development cases only (independent loader cohort and dense_case); "
                 "no holdout, no stop rule (lot C2), no performance claim by itself",
        "timing": "warm process; per repetition the (case, method) order is shuffled with the "
                  "fixed seed; `check` reads a bundle exported once before the timed trials",
        "memory": "cumulative process peak RSS, including imports and earlier trials",
        "seed": SEED, "cohort_seed": COHORT_SEED, "repetitions": repetitions,
        "cohort": cohort, "sizes": list(sizes), "max_seconds": max_seconds,
        "machine": machine(), "software": receipt(),
        "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "module_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                          for name in ("src/symq/labs/stream_proof_bundle.py",
                                       "src/symq/labs/anchored_stream.py",
                                       "src/symq/labs/kraus_graph.py",
                                       "src/symq/labs/lrat_export.py",
                                       "src/symq/labs/lrat_rup.py")},
        "cases": public, "trials": trials, "summary": summarize(public, trials),
        "disagreements": disagreements, "unsupported": unsupported,
        "seconds": time.perf_counter() - started,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--report", type=Path,
                        help="print the summary and table of a recorded run and exit")
    parser.add_argument("--repetitions", type=int, default=15)
    parser.add_argument("--cohort", type=int, default=40,
                        help="number of programs from the independent loader cohort")
    parser.add_argument("--sizes", type=int, nargs="*", default=list(SIZES),
                        help="dense_case sizes, each equivalent and mutant")
    parser.add_argument("--max-seconds", type=float, default=10.0, help="per-call deadline")
    args = parser.parse_args()
    if args.report is not None:
        print(report(json.loads(args.report.read_text("utf-8"))))
        return
    if args.output is None:
        parser.error("--output is required unless --report is given")
    record = run(args.repetitions, args.cohort, tuple(args.sizes), args.max_seconds)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(report(record))
    if record["disagreements"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
