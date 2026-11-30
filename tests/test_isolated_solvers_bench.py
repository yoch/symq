"""Lot S3 harness: the amended decision rule, read from synthetic records (no timing asserted).

The rule (protocol amendment of 2026-11-30): the median over the eight frozen cells of the
per-cell median paired ratio ``isolated_cadical / inprocess_glucose`` is at most 0.80, and no
cell is slower, a cell counting as slower only if its ratio exceeds both 1.10 and the worst A/A
cell ratio of the same run. Undecided trials count at the budget.
"""
from __future__ import annotations

import json

import pytest

from benchmarks import isolated_solvers as bench
from benchmarks import perf_families, stage_profile
from symq import Circuit

AMENDMENT_CELLS = {
    "gf2n-impl-n6-equiv", "gf2n-impl-n6-rare",
    "random-variant-gates120-seed32-width20-equiv", "random-variant-gates120-seed32-width20-rare",
    "random-variant-gates200-seed33-width32-equiv", "random-variant-gates200-seed33-width32-rare",
    "kmb-gf16-original-vs-tower", "kmb-gf64-original-vs-tower",
}


def _sample(repetition: int, seconds: float, outcome: str = "equivalent") -> dict:
    return {"repetition": repetition, "position": 0, "outcome": outcome, "seconds": seconds,
            "stages": {"export": 0.001, "worker": seconds, "replay": 0.0},
            "worker_solve_seconds": seconds / 2}


def _record(ratios: dict[str, dict[str, float]] | None = None, *, repetitions: int = 15,
            cells: tuple[str, ...] = bench.CELLS, base: float = 1.0) -> dict:
    """Every arm at a constant ratio to a baseline of ``base`` seconds (default ratio 1.0)."""
    ratios = ratios or {}
    record = {
        "started_utc": "2026-11-30T00:00:00+00:00", "finished_utc": "2026-11-30T00:01:00+00:00",
        "configuration": {"repetitions": repetitions, "seed": 1, "budget_seconds": 5.0,
                          "warmup": 0, "arms": list(bench.ARMS), "cells": list(cells)},
        "environment": {"cpu_model": "synthetic", "cpu_count": 1, "python_version": "3.x"},
        "receipt": {"python_sat": "x", "symq_version": "x", "git_commit": None,
                    "git_dirty": None},
        "peak_rss_kib": {"self": 1, "children": 2},
        "cells": [],
    }
    for cell in cells:
        samples = {}
        for arm in bench.ARMS:
            factor = 1.0 if arm == bench.BASELINE else ratios.get(cell, {}).get(arm, 1.0)
            samples[arm] = [_sample(r, base * factor) for r in range(repetitions)]
        record["cells"].append({"id": cell, "family": "synthetic", "expected": "equivalent",
                                "width": 1, "gates": [0, 0], "samples": samples})
    return record


def _all(arm: str, value: float, **overrides: float) -> dict[str, dict[str, float]]:
    table = {cell: {arm: value} for cell in bench.CELLS}
    for cell, ratio in overrides.items():
        table[cell][arm] = ratio
    return table


def test_the_cells_are_the_frozen_development_cells_of_the_amendment():
    assert set(bench.CELLS) == AMENDMENT_CELLS and len(bench.CELLS) == 8
    manifest = perf_families.load_manifest()
    partition = {entry["id"]: entry["partition"] for entry in manifest["pairs"]}
    families = [cell for cell in bench.CELLS if not cell.startswith("kmb-")]
    assert all(partition[cell] == "development" for cell in families)
    assert {cell for cell in bench.CELLS if cell.startswith("kmb-")} <= set(
        stage_profile.COMPARATIVE_CLASSICAL)
    assert bench.ARMS == ("inprocess_glucose", "inprocess_glucose_aa", "isolated_glucose",
                          "isolated_cadical")
    with pytest.raises(ValueError, match="not a frozen S3 cell"):
        bench.cases(("gf2n-impl-n5-equiv",))


def test_a_clear_gain_meets_the_rule():
    result = bench.decision(_record(_all(bench.DECIDING, 0.5)))
    assert result["complete"] and result["verdict"] == "rule met"
    assert result[bench.DECIDING]["median_ratio"] == pytest.approx(0.5)
    assert result[bench.DECIDING]["slower_cells"] == []
    assert result["worst_aa_ratio"] == pytest.approx(1.0)
    assert result["slower_threshold"] == pytest.approx(1.10)


@pytest.mark.parametrize(("median", "met"), [(0.80, True), (0.81, False), (1.0, False)])
def test_the_median_condition(median, met):
    result = bench.decision(_record(_all(bench.DECIDING, median)))
    assert result[bench.DECIDING]["rule_met"] is met
    assert result["verdict"] == ("rule met" if met else "rule not met")


def test_a_slower_cell_is_bounded_by_both_1_10_and_the_worst_aa_ratio():
    first, second = bench.CELLS[0], bench.CELLS[1]
    # A/A noise below 1.10: the floor 1.10 decides, and a 1.2 cell is slower.
    ratios = _all(bench.DECIDING, 0.5, **{first: 1.2})
    ratios[second][bench.AA] = 1.05
    result = bench.decision(_record(ratios))
    assert result["slower_threshold"] == pytest.approx(1.10)
    assert result[bench.DECIDING]["slower_cells"] == [first]
    assert result["verdict"] == "rule not met"
    # A/A noise above 1.2: the same cell is within the noise of the run.
    ratios[second][bench.AA] = 1.25
    result = bench.decision(_record(ratios))
    assert result["slower_threshold"] == pytest.approx(1.25)
    assert result[bench.DECIDING]["slower_cells"] == []
    assert result["verdict"] == "rule met"
    # "Exceeds" is strict: a ratio equal to the worst A/A ratio is not slower.
    ratios[first][bench.DECIDING] = 1.25
    assert bench.decision(_record(ratios))[bench.DECIDING]["slower_cells"] == []
    ratios[first][bench.DECIDING] = 1.26
    assert bench.decision(_record(ratios))[bench.DECIDING]["slower_cells"] == [first]


def test_censored_trials_count_at_the_budget_and_are_reported():
    record = _record(_all(bench.DECIDING, 0.5), base=2.0)
    cell = record["cells"][0]
    # The CaDiCaL arm runs out of time in every repetition: 5 s over 2 s.
    cell["samples"][bench.DECIDING] = [_sample(r, 5.03, "inconclusive") for r in range(15)]
    # The baseline of another cell runs out of time: 1 s over 5 s.
    other = record["cells"][1]
    other["samples"][bench.BASELINE] = [_sample(r, 5.02, "inconclusive") for r in range(15)]
    other["samples"][bench.DECIDING] = [_sample(r, 1.0) for r in range(15)]
    result = bench.decision(record)
    rows = {row["id"]: row for row in result["cells"]}
    assert rows[cell["id"]]["ratios"][bench.DECIDING] == pytest.approx(2.5)
    assert rows[cell["id"]]["censored"][bench.DECIDING] == 15
    assert rows[other["id"]]["ratios"][bench.DECIDING] == pytest.approx(0.2)
    assert rows[other["id"]]["censored"][bench.BASELINE] == 15
    assert result[bench.DECIDING]["slower_cells"] == [cell["id"]]
    assert result["verdict"] == "rule not met"


def test_ratios_are_paired_by_repetition():
    record = _record()
    cell = record["cells"][0]
    cell["samples"][bench.BASELINE] = [_sample(r, 1.0 + r) for r in range(15)]
    cell["samples"][bench.DECIDING] = [_sample(r, (1.0 + r) * 0.6) for r in range(15)]
    # The repetition-0 baseline is missing: that CaDiCaL trial cannot be paired.
    del cell["samples"][bench.BASELINE][0]
    ratios = bench.paired_ratios(cell, bench.DECIDING, 5.0)
    assert len(ratios) == 14 and all(r == pytest.approx(0.6) for r in ratios)


@pytest.mark.parametrize(("cells", "repetitions", "problem"), [
    (bench.CELLS[:7], 15, "7 of 8 frozen cells"),
    (bench.CELLS, 1, "1 repetition(s), fewer than 15"),
])
def test_an_incomplete_run_is_not_a_decision(cells, repetitions, problem):
    result = bench.decision(_record({cell: {bench.DECIDING: 0.1} for cell in cells},
                                    repetitions=repetitions, cells=cells))
    assert not result["complete"]
    assert result["verdict"].startswith("not a decision") and problem in result["verdict"]
    assert result[bench.DECIDING]["rule_met"]  # the numbers alone would have met it


def test_report_and_report_command(tmp_path, capsys):
    record = _record(_all(bench.DECIDING, 0.7, **{bench.CELLS[3]: 1.4}))
    text = bench.report(record)
    for cell in bench.CELLS:
        assert f"`{cell}`" in text
    assert "Reading: **rule not met**" in text
    assert f"slower cells: `{bench.CELLS[3]}`" in text
    assert "start-up and transport" in text and "(0/15)" in text
    path = tmp_path / "record.json"
    path.write_text(json.dumps(record), "utf-8")
    assert bench.main(["--report", str(path)]) == 0
    assert capsys.readouterr().out.strip() == text


def test_run_interleaves_every_arm_and_aborts_on_a_wrong_verdict(monkeypatch):
    def fake(arm: str, log: list[tuple[str, str]]):
        def runner(case: dict, budget: float) -> dict:
            log.append((case["id"], arm))
            return {"outcome": case["expected"], "detail": "", "stages": {},
                    "worker_solve_seconds": None}
        return runner

    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(bench, "RUNNERS", {arm: fake(arm, calls) for arm in bench.ARMS})
    monkeypatch.setattr(bench, "receipt", lambda: {"python_sat": None})
    selected = [{"id": name, "family": "synthetic", "expected": "equivalent",
                 "left": Circuit(1), "right": Circuit(1)} for name in ("a", "b")]
    record = bench.run(selected, repetitions=3, seed=5, budget=1.0, warmup=1)
    assert len(calls) == 2 * 4 * (3 + 1)  # one untimed warm-up pass
    for cell in record["cells"]:
        assert all(len(cell["samples"][arm]) == 3 for arm in bench.ARMS)
        assert sorted(s["repetition"] for s in cell["samples"][bench.BASELINE]) == [0, 1, 2]
    again: list[tuple[str, str]] = []
    monkeypatch.setattr(bench, "RUNNERS", {arm: fake(arm, again) for arm in bench.ARMS})
    bench.run(selected, repetitions=3, seed=5, budget=1.0, warmup=1)
    assert again == calls  # the seeded order is reproducible
    assert record["configuration"]["cells"] == ["a", "b"]
    assert record["kind"] == bench.KIND and record["claim"].startswith("none")

    monkeypatch.setattr(bench, "RUNNERS", {arm: (lambda case, budget: {"outcome": "different"})
                                           for arm in bench.ARMS})
    with pytest.raises(SystemExit, match="wrong verdict"):
        bench.run(selected, repetitions=1, seed=5, budget=1.0, warmup=0)


def test_the_evidence_page_is_regenerated_from_its_checksummed_record():
    import hashlib
    from pathlib import Path

    evidence = Path(__file__).resolve().parents[1] / "docs" / "evidence"
    record_path = evidence / "data" / "2026-11-30-isolated-solvers" / "isolated-solvers.json"
    sums = dict(reversed(line.split()) for line in
                (record_path.parent / "SHA256SUMS").read_text("utf-8").splitlines() if line)
    assert hashlib.sha256(record_path.read_bytes()).hexdigest() == sums[record_path.name]
    text = record_path.read_text("utf-8")
    assert "/home/" not in text and "/tmp/" not in text and "/root" not in text
    record = json.loads(text)
    assert record["receipt"]["git_dirty"] is False
    assert record["configuration"]["repetitions"] == 15
    assert [cell["id"] for cell in record["cells"]] == list(bench.CELLS)
    page = (evidence / "2026-11-30-isolated-solvers.md").read_text("utf-8")
    start, end = "<!-- isolated-solvers:report -->\n", "<!-- /isolated-solvers:report -->"
    block = page.split(start, 1)[1].split(end, 1)[0].strip()
    assert block == bench.report(record).strip()
    result = bench.decision(record)
    assert result["complete"] and result["verdict"] == "rule not met"
