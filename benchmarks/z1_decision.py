"""Lot Z1's stop rule over paired quick-benchmark rounds, with the A/A-bounded worst case.

Every round directory is a ``benchmarks.paired`` round: ``<split>-base.json`` and
``<split>-head.json`` written by ``python -m benchmarks.quick``. The A/B rounds hold the baseline
(``base``) and the candidate (``head``). The A/A rounds hold the baseline twice, the second run
stored as ``head``, measured in the same session and interleaved like the A/B runs. Each set is
pooled by :func:`benchmarks.paired.ratios` (per side, the minimum of the per-round medians of a
cell; only cells ``ok`` in every record), then restricted to one backend and one workload.

The rule, from ``docs/plans/2026-11-29-performance-roadmap.md`` (lot Z1 and the 2026-11-30
protocol amendment), over the cells of every given split together:

* the median gain, ``1 - median(head/base)``, is at least 5 %;
* no cell is slower, where slower means a ratio above both 1.10 and the worst A/A ratio.

    bash benchmarks/z1_rounds.sh HEAD_TREE BASE_TREE runs 15 5 dev synthetic
    python -m benchmarks.z1_decision --ab runs/r*/ab --aa runs/r*/aa --split dev --split synthetic

``benchmarks/z1_rounds.sh`` runs ``python -m benchmarks.quick`` from the head tree in every arm;
only ``PYTHONPATH`` changes, so both builds are timed by the same harness. Each round holds the
three arms (base, head, and base again for the A/A side), in an order rotated every round.

The A/A arm must cover exactly the A/B cells, and come from one baseline: both of its sides, and
the ``base`` side of every A/B record, must carry the same source receipt.
"""
from __future__ import annotations

import argparse
import statistics
from pathlib import Path

try:  # ``python -m benchmarks.z1_decision``
    from .paired import REGRESSION, load, machine_signature, ratios
except ImportError:  # executed as a script
    from paired import REGRESSION, load, machine_signature, ratios

MIN_GAIN = 0.05
"""At least 5 % median gain: a median head/base ratio of at most 0.95."""


def _identity(record: dict) -> tuple:
    receipt = record.get("receipt", {})
    native = receipt.get("native") or {}
    return (receipt.get("git_commit"), receipt.get("git_dirty"), receipt.get("source_sha256"),
            native.get("sha256"), native.get("abi"))


def _check_baselines(ab: list[Path], aa: list[Path], splits: list[str]) -> tuple:
    baselines, machines = set(), set()
    for split in splits:
        for directory in aa:
            base, again = load(directory, split)
            if _identity(base) != _identity(again):
                raise ValueError(f"{directory} {split}: the A/A sides measured different code")
            baselines.add(_identity(base))
            machines.add(machine_signature(base))
        for directory in ab:
            base = load(directory, split)[0]
            baselines.add(_identity(base))
            machines.add(machine_signature(base))
    if len(baselines) != 1:
        raise ValueError("the A/B base and the A/A runs do not all measure one baseline")
    if len(machines) != 1:
        raise ValueError("the A/B and A/A rounds were measured on different machines")
    return baselines.pop()


def cell_ratios(rounds: list[Path], splits: list[str], backend: str, workload: str
                ) -> dict[tuple[str, str], float]:
    """``(split, circuit) -> head/base`` pooled over ``rounds``."""
    out = {}
    for split in splits:
        for (circuit, cell_workload), (old, new) in ratios(rounds, split, backend).items():
            if cell_workload == workload:
                out[(split, circuit)] = new / old
    return out


def decide(ab: list[Path], aa: list[Path], splits: list[str], *, backend: str = "zdd-native",
           workload: str = "simulate", min_gain: float = MIN_GAIN,
           regression: float = REGRESSION) -> dict:
    if not ab or not aa:
        raise ValueError("the rule needs at least one A/B and one A/A round")
    baseline = _check_baselines(ab, aa, splits)
    candidate = cell_ratios(ab, splits, backend, workload)
    noise = cell_ratios(aa, splits, backend, workload)
    if not candidate:
        raise ValueError(f"no comparable {backend} {workload} cell in the A/B rounds")
    if set(candidate) != set(noise):
        missing = sorted(set(candidate) ^ set(noise))
        raise ValueError(f"the A/A arm does not cover exactly the A/B cells: {missing}")
    median = statistics.median(candidate.values())
    worst_aa = max(noise.values())
    bound = max(regression, worst_aa)
    slower = sorted(key for key, value in candidate.items() if value > bound)
    gain = 1 - median
    return {
        "backend": backend, "workload": workload, "splits": list(splits),
        "ab_rounds": len(ab), "aa_rounds": len(aa), "cells": len(candidate),
        "baseline": baseline, "median_ratio": median, "median_gain": gain,
        "geometric_mean_ratio": statistics.geometric_mean(candidate.values()),
        "best_ratio": min(candidate.values()), "worst_ratio": max(candidate.values()),
        "worst_aa_ratio": worst_aa, "slower_bound": bound, "slower": slower,
        "ratios": candidate, "aa_ratios": noise,
        "min_gain": min_gain, "gain_met": gain >= min_gain, "worst_case_met": not slower,
        "met": gain >= min_gain and not slower,
    }


def report(result: dict) -> str:
    def verdict(met: bool) -> str:
        return "met" if met else "not met"

    slower = ", ".join("/".join(key) for key in result["slower"])
    lines = [(f"{result['backend']} {result['workload']}: {result['cells']} cells, "
              f"{result['ab_rounds']} A/B and {result['aa_rounds']} A/A round(s), "
              f"splits {', '.join(result['splits'])}"),
             "",
             "| Split | Circuit | A/B ratio (head/base) | A/A ratio |",
             "| --- | --- | --- | --- |"]
    for key in sorted(result["ratios"]):
        lines.append(f"| {key[0]} | {key[1]} | {result['ratios'][key]:.3f} | "
                     f"{result['aa_ratios'][key]:.3f} |")
    lines.append("")
    lines.append(f"median ratio {result['median_ratio']:.3f}, median gain "
                 f"{100 * result['median_gain']:.1f} % (needs >= "
                 f"{100 * result['min_gain']:.0f} %): {verdict(result['gain_met'])}")
    lines.append(f"worst A/A ratio {result['worst_aa_ratio']:.3f}, slower bound "
                 f"{result['slower_bound']:.3f}, slower cells {len(result['slower'])}"
                 + (f" ({slower})" if slower else "")
                 + f": {verdict(result['worst_case_met'])}")
    lines.append(f"geometric mean {result['geometric_mean_ratio']:.3f}, best "
                 f"{result['best_ratio']:.3f}, worst {result['worst_ratio']:.3f} (information)")
    lines.append(f"Z1 stop rule: {'MET' if result['met'] else 'NOT MET'}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ab", type=Path, nargs="+", required=True, help="A/B round directories")
    parser.add_argument("--aa", type=Path, nargs="+", required=True, help="A/A round directories")
    parser.add_argument("--split", action="append", required=True,
                        choices=("dev", "holdout", "extension", "synthetic"))
    parser.add_argument("--backend", default="zdd-native")
    parser.add_argument("--workload", default="simulate")
    args = parser.parse_args(argv)
    print(report(decide(args.ab, args.aa, args.split, backend=args.backend,
                        workload=args.workload)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
