"""The S4 measurement harness: its decision rule on synthetic records, and a one-case smoke run.

No timing threshold is asserted: the synthetic records fix every duration, and the smoke run
checks the record's structure and verdicts, never its times.
"""
from __future__ import annotations

import json
import math

import pytest

from benchmarks import parity_encoding as bench


def trials(*seconds: float, undecided: int = 0) -> list[dict]:
    decided = [{"outcome": "equivalent", "seconds": value} for value in seconds]
    return decided + [{"outcome": "inconclusive", "seconds": 4.9,
                       "detail": "wall-clock budget exhausted"}] * undecided


def synthetic(medians: dict[str, dict[str, float]], *, repetitions: int = 15,
              cases: int | None = None) -> dict:
    """A record whose every arm has three trials with the given median (and spread around it)."""
    cells = []
    for name, by_arm in medians.items():
        cells.append({"id": name, "family": "synthetic", "expected": "equivalent", "width": 2,
                      "gates": [1, 1],
                      "cnf": {arm: {"variables": 3, "clauses": 4, "and_variables": 0,
                                    "xor_variables": 0} for arm in bench.ARMS},
                      "trials": {arm: trials(value * 0.5, value, value * 3.0)
                                 for arm, value in by_arm.items()}})
    return {"name": bench.NAME, "schema_version": bench.SCHEMA_VERSION,
            "configuration": {"repetitions": repetitions, "seconds": 5.0, "seed": 1,
                              "sources": list(bench.SOURCES), "only": None,
                              "arms": list(bench.ARMS)},
            "environment": {"python_version": "3", "cpu_model": "synthetic"},
            "receipt": {"git_commit": None, "git_dirty": None, "python_sat": None},
            "started_at": "t0", "finished_at": "t1", "cases": cells}


def arms(default: float, aa: float, whole: float, nearest: float) -> dict[str, float]:
    return {"default": default, "default_aa": aa, "parity_whole": whole,
            "parity_nearest": nearest}


def test_the_geometric_mean_gain_is_taken_over_case_median_ratios():
    record = synthetic({"a": arms(1.0, 1.0, 0.5, 1.0), "b": arms(2.0, 2.0, 1.0, 2.0),
                        "c": arms(1.0, 1.0, 1.0, 1.0)})
    result = bench.decision(record)
    assert math.isclose(result["arms"]["parity_whole"]["geomean_gain"], 4 ** (1 / 3))
    assert math.isclose(result["arms"]["parity_nearest"]["geomean_gain"], 1.0)
    assert result["arms"]["parity_whole"]["meets_rule"] is True
    assert result["arms"]["parity_nearest"]["meets_rule"] is False
    assert result["slower_threshold"] == bench.SLOWER_FLOOR


def test_a_case_is_slower_only_above_both_1_10_and_the_worst_aa_ratio():
    # The A/A arm itself drifts to 1.25 on case "noisy": the bound becomes 1.25.
    record = synthetic({"noisy": arms(1.0, 1.25, 0.2, 0.2),
                        "mild": arms(1.0, 1.0, 1.2, 0.2),       # 1.20: above 1.10, below 1.25
                        "bad": arms(1.0, 1.0, 0.2, 1.3)})       # 1.30: above both
    result = bench.decision(record)
    assert math.isclose(result["aa_worst_ratio"], 1.25)
    assert math.isclose(result["slower_threshold"], 1.25)
    assert result["arms"]["parity_whole"]["slower"] == []
    assert result["arms"]["parity_whole"]["meets_rule"] is True
    assert result["arms"]["parity_nearest"]["slower"] == ["bad"]
    assert result["arms"]["parity_nearest"]["meets_rule"] is False


def test_without_aa_noise_the_floor_is_1_10():
    record = synthetic({"x": arms(1.0, 0.9, 1.11, 0.1), "y": arms(1.0, 1.0, 0.1, 1.10)})
    result = bench.decision(record)
    assert result["slower_threshold"] == bench.SLOWER_FLOOR
    assert result["arms"]["parity_whole"]["slower"] == ["x"]
    assert result["arms"]["parity_nearest"]["slower"] == []  # exactly 1.10 is not above


def test_a_gain_below_1_2_does_not_meet_the_rule_even_with_no_slower_case():
    record = synthetic({"x": arms(1.0, 1.0, 1 / 1.19, 1 / 1.21)})
    result = bench.decision(record)
    assert result["arms"]["parity_whole"]["meets_rule"] is False
    assert result["arms"]["parity_nearest"]["meets_rule"] is True


def test_undecided_trials_count_at_the_budget_and_are_reported():
    cell_trials = trials(0.1, undecided=2)  # median of (0.1, 5.0, 5.0) is 5.0
    assert bench.median_seconds(cell_trials, 5.0) == 5.0
    record = synthetic({"x": arms(1.0, 1.0, 1.0, 1.0)})
    record["cases"][0]["trials"]["parity_whole"] = cell_trials
    result = bench.decision(record)
    assert result["arms"]["parity_whole"]["undecided_trials"] == 2
    assert result["arms"]["parity_whole"]["slower"] == ["x"]


def test_a_short_or_partial_run_is_marked_as_a_smoke_run():
    full = {f"c{i}": arms(1.0, 1.0, 1.0, 1.0) for i in range(bench.DECLARED_CASES)}
    assert bench.decision(synthetic(full))["complete"] is True
    assert bench.decision(synthetic(full, repetitions=1))["complete"] is False
    assert bench.decision(synthetic({"c": arms(1.0, 1.0, 1.0, 1.0)}))["complete"] is False
    assert "SMOKE RUN" in bench.report(synthetic(full, repetitions=1))


def test_the_report_names_every_case_and_arm(tmp_path):
    record = synthetic({"a": arms(1.0, 1.0, 0.5, 2.0)})
    text = bench.report(record)
    assert "`a`" in text and "parity_whole" in text and "parity_nearest" in text
    path = tmp_path / "record.json"
    path.write_text(json.dumps(record), "utf-8")
    printed: list[str] = []
    assert bench.main(["--report", str(path)], out=printed.append) == 0
    assert printed == [text]


def test_the_harness_has_no_holdout_option():
    with pytest.raises(SystemExit):
        bench.main(["--partition", "holdout"])
    with pytest.raises(SystemExit):
        bench.main(["--allow-holdout"])


def test_the_declared_cases_are_the_development_pairs_and_the_comparative_cases():
    from benchmarks import perf_families, stage_profile

    families = [case["id"] for case in bench.cases(("families",))]
    assert families == [pair.id for pair in perf_families.pairs("development")]
    assert len(families) == 36
    assert len(stage_profile.COMPARATIVE_CLASSICAL) == 9
    assert bench.DECLARED_CASES == 36 + 9


@pytest.mark.sat
def test_a_one_repetition_smoke_run_records_sizes_outcomes_and_provenance():
    record = bench.run(repetitions=1, seconds=30.0, sources=("families",),
                       only=("gf2n-impl-n3-equiv", "gf2n-impl-n3-mutant"), progress=False)
    assert record["configuration"]["repetitions"] == 1
    assert {"environment", "receipt", "peak_rss_kib", "started_at", "finished_at"} <= set(record)
    for cell in record["cases"]:
        assert set(cell["trials"]) == set(bench.ARMS)
        assert cell["cnf"]["default"] == {**cell["cnf"]["default_aa"],
                                          "python_peak_bytes":
                                              cell["cnf"]["default"]["python_peak_bytes"]}
        for arm in bench.ARMS:
            (trial,) = cell["trials"][arm]
            assert trial["outcome"] == cell["expected"]
            assert cell["warmup"][arm] == cell["expected"]
    assert bench.decision(record)["complete"] is False


def test_the_evidence_page_is_regenerated_from_its_checksummed_record():
    import hashlib
    from pathlib import Path

    evidence = Path(__file__).resolve().parents[1] / "docs" / "evidence"
    record_path = evidence / "data" / "2026-11-30-parity-encoding" / "parity-encoding.json"
    sums = dict(reversed(line.split()) for line in
                (record_path.parent / "SHA256SUMS").read_text("utf-8").splitlines() if line)
    assert hashlib.sha256(record_path.read_bytes()).hexdigest() == sums[record_path.name]
    text = record_path.read_text("utf-8")
    assert "/home/" not in text and "/tmp/" not in text and "/root" not in text
    record = json.loads(text)
    assert record["receipt"]["git_dirty"] is False
    assert record["configuration"]["repetitions"] == 15
    page = (evidence / "2026-11-30-parity-encoding.md").read_text("utf-8")
    start, end = "<!-- parity-encoding:report -->\n", "<!-- /parity-encoding:report -->"
    block = page.split(start, 1)[1].split(end, 1)[0].strip()
    assert block == bench.report(record).strip()
    result = bench.decision(record)
    assert result["complete"] and result["cases"] == bench.DECLARED_CASES
    assert not any(arm["meets_rule"] for arm in result["arms"].values())
