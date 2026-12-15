"""Time and memory of the native ZDD operation cache, lossless or bounded (roadmap lot Z2).

The native core caches every XOR and product it computes. The default cache is lossless: it
grows, rehashing, as long as the computation needs it. ``cache_limit=n`` makes it a bounded,
direct-mapped (lossy) cache of at most ``n`` entries. A dropped entry is recomputed to the same
hash-consed node, so a bound changes the cost, never the result. This harness measures that
cost against the memory it saves.

Each trial runs in a fresh process (``symq.experimental.execution.run_isolated``), so the peak
RSS it reports belongs to that trial alone. The process rebuilds its pair from the frozen
manifest by identifier: no circuit crosses the process boundary.

Arms are ``lossless``, ``lossless_aa`` (the same configuration again, the A/A arm of the
2026-11-30 protocol amendment) and one arm per ``cache_limit`` of the grid. Every arm is run in
the default identity order. ``--orders identity auto`` adds the structural order as information.
The recommendation rule is applied by :func:`decision`.

    python -m benchmarks.cache_pareto --output cache.json
    python -m benchmarks.cache_pareto --report cache.json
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

try:  # ``python -m benchmarks.cache_pareto``
    from . import perf_families
    from .environment import machine, receipt
except ImportError:  # executed as a script
    import perf_families  # type: ignore[no-redef]
    from environment import machine, receipt  # type: ignore[no-redef]

GRID = (1 << 16, 1 << 18, 1 << 20, 1 << 22)
ORDERS = ("identity", "auto")
RULE = {"median_time_ratio_max": 1.05, "worst_ratio_floor": 1.10, "rss_ratio_max": 0.80}


def arms() -> tuple[str, ...]:
    return ("lossless", "lossless_aa", *(f"limit-2^{n.bit_length() - 1}" for n in GRID))


def _limit(arm: str) -> int | None:
    return None if arm.startswith("lossless") else 1 << int(arm.split("^")[1])


def cases(source: str = "all") -> list[str]:
    """Identifiers of the development pairs measured (families, comparative cases, or both)."""
    from .stage_profile import _cases

    return [case["id"] for case in _cases(source, "development")]


def _pair(identifier: str) -> dict:
    """Rebuild one development pair by identifier, checking its frozen digests."""
    for entry in perf_families.load_manifest()["pairs"]:
        if entry["id"] == identifier and entry["partition"] == "development":
            pair = perf_families._build(entry)
            if (perf_families.digest(pair.left) != entry["left_sha256"]
                    or perf_families.digest(pair.right) != entry["right_sha256"]):
                raise ValueError(f"{identifier}: circuits differ from the frozen digests")
            return {"id": identifier, "expected": pair.expected, "left": pair.left,
                    "right": pair.right}
    from .comparative import load_manifest
    from .comparative_worker import build_case

    case = next(c for c in load_manifest()["cases"] if c["id"] == identifier)
    left, right, _ = build_case(case)
    return {"id": identifier, "expected": case["expected"], "left": left, "right": right}


def trial(identifier: str, cache_limit: int | None, order: str, seconds: float,
          max_nodes: int) -> dict:
    """One check in this process: outcome, decision seconds, node and cache statistics."""
    from symq import Budget, ResourceLimitExceeded
    from symq.backends import make_algebra, simulate
    from symq.equivalence import _compare, _with_order

    case = _pair(identifier)
    left, right = case["left"], case["right"]
    options = {} if cache_limit is None else {"cache_limit": cache_limit}
    options = _with_order("zdd-native", None if order == "identity" else order, left, right,
                          options)
    started = time.perf_counter()
    try:
        algebra = make_algebra("zdd-native", left.width, Budget(max_seconds=seconds,
                                                                 max_nodes=max_nodes), **options)
        result = _compare(algebra, left, right, simulate(left, algebra), simulate(right, algebra),
                          algebra.stats)
    except ResourceLimitExceeded as error:
        return {"outcome": "censored", "reason": str(error.resource),
                "seconds": time.perf_counter() - started}
    elapsed = time.perf_counter() - started
    outcome = "equivalent" if result.equivalent else "different"
    if outcome != case["expected"]:
        raise AssertionError(f"{identifier}: {outcome}, expected {case['expected']}")
    info, memory = algebra.cache_info(), algebra.memory_info()
    return {"outcome": outcome, "seconds": elapsed, "nodes": algebra.node_count,
            "cache_capacity": info["capacity"], "cache_misses": info["misses"],
            "cache_bytes": memory["cache_bytes"], "manager_bytes": memory["manager_bytes"]}


def run(*, repetitions: int, seconds: float, max_nodes: int, seed: int,
        orders: tuple[str, ...], source: str = "all", only: tuple[str, ...] | None = None,
        memory_bytes: int = 3 << 30, progress: bool = True) -> dict:
    from symq.experimental.execution import HardLimits, run_isolated

    identifiers = [i for i in cases(source) if only is None or i in only]
    limits = HardLimits(wall_seconds=seconds + 30.0, memory_bytes=memory_bytes)
    started_utc = datetime.now(UTC).isoformat(timespec="seconds")
    cells = {(i, order, arm): {"id": i, "order": order, "arm": arm, "cache_limit": _limit(arm),
                               "trials": []}
             for i in identifiers for order in orders for arm in arms()}
    rng = random.Random(seed)
    for repetition in range(repetitions):
        plan = list(cells)
        rng.shuffle(plan)
        for key in plan:
            identifier, order, arm = key
            isolated = run_isolated(trial, identifier, _limit(arm), order, seconds, max_nodes,
                                    limits=limits)
            row = dict(isolated.value) if isolated.status == "completed" else {
                "outcome": "censored", "reason": isolated.reason}
            row.update(repetition=repetition, status=isolated.status,
                       wall_seconds=isolated.wall_seconds, peak_rss_bytes=isolated.peak_rss_bytes)
            cells[key]["trials"].append(row)
        if progress:
            print(f"repetition {repetition + 1}/{repetitions} done", file=sys.stderr, flush=True)
    return {"name": "symq-cache-pareto-v1",
            "configuration": {"repetitions": repetitions, "seconds": seconds,
                              "max_nodes": max_nodes, "seed": seed, "orders": list(orders),
                              "grid": list(GRID), "source": source,
                              "only": None if only is None else sorted(only),
                              "memory_bytes": memory_bytes, "rule": RULE,
                              "isolation": "one fresh process per trial (run_isolated)"},
            "started_utc": started_utc,
            "finished_utc": datetime.now(UTC).isoformat(timespec="seconds"),
            "environment": machine(), "receipt": receipt(), "cells": list(cells.values())}


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def cell_summary(cell: dict) -> dict:
    decided = [t for t in cell["trials"] if t["outcome"] in ("equivalent", "different")]
    complete = len(decided) == len(cell["trials"])
    return {"seconds": _median([t["seconds"] for t in decided]) if complete else None,
            "rss": _median([t["peak_rss_bytes"] for t in decided
                            if t.get("peak_rss_bytes")]) if complete else None,
            "capacity": max((t.get("cache_capacity") or 0 for t in decided), default=0),
            "censored": len(cell["trials"]) - len(decided)}


def decision(record: dict, order: str = "identity") -> dict:
    """The recommendation rule of the protocol amendment, per bounded arm, in one order.

    A case enters the time ratios only if both the lossless arm and the arm decided every
    trial. A case the lossless arm decides but the arm does not counts as infinitely slower.
    The worst-case bound is max(1.10, worst lossless_aa/lossless ratio). The RSS condition is
    the median peak-RSS ratio over the cases whose lossless cache grew beyond the arm's limit,
    at most 0.80. At least one such case must exist.
    """
    by = {(c["id"], c["arm"]): cell_summary(c) for c in record["cells"] if c["order"] == order}
    identifiers = sorted({i for i, _ in by})
    aa = [by[i, "lossless_aa"]["seconds"] / by[i, "lossless"]["seconds"] for i in identifiers
          if by[i, "lossless"]["seconds"] and by[i, "lossless_aa"]["seconds"]]
    bound = max([RULE["worst_ratio_floor"], *aa])
    result = {"order": order, "aa_worst": max(aa) if aa else None, "worst_bound": bound,
              "arms": {}}
    for arm in arms()[2:]:
        ratios, rss, grown = [], [], 0
        for i in identifiers:
            base, cell = by[i, "lossless"], by[i, arm]
            if base["seconds"] is None:
                continue
            ratios.append(float("inf") if cell["seconds"] is None
                          else cell["seconds"] / base["seconds"])
            if base["capacity"] > _limit(arm):
                grown += 1
                if cell["rss"] and base["rss"]:
                    rss.append(cell["rss"] / base["rss"])
        median = _median(ratios)
        worst = max(ratios) if ratios else None
        rss_median = _median(rss)
        recommend = bool(ratios and grown and median <= RULE["median_time_ratio_max"]
                         and worst <= bound and rss_median is not None
                         and rss_median <= RULE["rss_ratio_max"])
        result["arms"][arm] = {"cases": len(ratios), "median_time_ratio": median,
                               "worst_time_ratio": worst, "cases_cache_beyond_limit": grown,
                               "median_rss_ratio_beyond_limit": rss_median,
                               "recommend": recommend}
    return result


def _fmt(value: float | None, digits: int = 3) -> str:
    return "—" if value is None else ("inf" if value == float("inf") else f"{value:.{digits}f}")


def report(record: dict) -> str:
    lines = []
    for order in record["configuration"]["orders"]:
        d = decision(record, order)
        lines += [(f"### Order `{order}` (A/A worst {_fmt(d['aa_worst'])}, worst-case bound "
                   f"{_fmt(d['worst_bound'])})"), "",
                  ("| arm | cases | median time ratio | worst time ratio | cases with cache beyond "
                   "limit | median peak-RSS ratio there | recommended |"),
                  "| --- | ---: | ---: | ---: | ---: | ---: | --- |"]
        for arm, row in d["arms"].items():
            lines.append(f"| {arm} | {row['cases']} | {_fmt(row['median_time_ratio'])} | "
                         f"{_fmt(row['worst_time_ratio'])} | {row['cases_cache_beyond_limit']} | "
                         f"{_fmt(row['median_rss_ratio_beyond_limit'])} | "
                         f"{'yes' if row['recommend'] else 'no'} |")
        lines.append("")
    lines += ["### Per case (identity order): median ms / median peak RSS MiB / cache entries", "",
              "| case | " + " | ".join(arms()) + " |",
              "| --- | " + " | ".join("---:" for _ in arms()) + " |"]
    by = {(c["id"], c["arm"]): cell_summary(c) for c in record["cells"]
          if c["order"] == "identity"}
    for identifier in sorted({i for i, _ in by}):
        cells = []
        for arm in arms():
            s = by[identifier, arm]
            if s["seconds"] is None:
                cells.append(f"censored {s['censored']}")
            else:
                cells.append(f"{s['seconds'] * 1e3:.3g} / {(s['rss'] or 0) / 2**20:.0f} / "
                             f"{s['capacity']}")
        lines.append(f"| `{identifier}` | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repetitions", type=int, default=15)
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument("--max-nodes", type=int, default=4_000_000)
    parser.add_argument("--seed", type=int, default=2026113001)
    parser.add_argument("--orders", nargs="+", choices=ORDERS, default=["identity"])
    parser.add_argument("--source", choices=("families", "comparative", "all"), default="all")
    parser.add_argument("--only", nargs="+", help="restrict to these pair identifiers")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    if args.report is not None:
        print(report(json.loads(args.report.read_text("utf-8"))))
        return 0
    if args.repetitions < 1 or args.seconds <= 0:
        parser.error("repetitions and seconds must be positive")
    record = run(repetitions=args.repetitions, seconds=args.seconds, max_nodes=args.max_nodes,
                 seed=args.seed, orders=tuple(args.orders), source=args.source,
                 only=None if args.only is None else tuple(args.only))
    if args.output is not None:
        args.output.write_text(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n",
                               "utf-8")
    print(report(record))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
