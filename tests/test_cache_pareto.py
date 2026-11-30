"""Lot Z2: the cache Pareto harness records what it ran and applies the predeclared rule.

No timing threshold is asserted: the decision logic is checked on synthetic records, and one
in-process trial checks that a bounded cache returns the same verdict as the lossless one.
"""
from __future__ import annotations

import pytest

from benchmarks import cache_pareto as cp


def _cell(identifier, arm, seconds, rss, capacity, outcome="equivalent"):
    return {"id": identifier, "order": "identity", "arm": arm, "cache_limit": cp._limit(arm),
            "trials": [{"outcome": outcome, "seconds": seconds, "peak_rss_bytes": rss,
                        "cache_capacity": capacity}]}


def _record(cells):
    return {"configuration": {"orders": ["identity"]}, "cells": cells}


def test_arm_names_and_limits():
    assert cp.arms()[:2] == ("lossless", "lossless_aa")
    assert [cp._limit(arm) for arm in cp.arms()[2:]] == list(cp.GRID)
    assert cp._limit("lossless") is None


def test_a_bound_is_recommended_only_with_time_and_memory_both_met():
    big, small = 1 << 25, 2048
    cells = []
    for arm in cp.arms():
        limited = cp._limit(arm)
        # case "grow": the lossless cache outgrows every limit; bounding it saves memory.
        cells.append(_cell("grow", arm, 1.0, 800 if limited is None else 100,
                           big if limited is None else limited))
        cells.append(_cell("tiny", arm, 0.001, 28, small))
    d = cp.decision(_record(cells))
    assert all(row["recommend"] for row in d["arms"].values())
    assert d["arms"]["limit-2^22"]["median_rss_ratio_beyond_limit"] == pytest.approx(0.125)

    slow = [c if not (c["id"] == "grow" and c["arm"] == "limit-2^16")
            else _cell("grow", "limit-2^16", 2.0, 100, 1 << 16) for c in cells]
    assert cp.decision(_record(slow))["arms"]["limit-2^16"]["recommend"] is False


def test_a_censored_bounded_arm_counts_as_infinitely_slower():
    cells = [_cell("c", arm, 1.0, 500, 1 << 25) for arm in cp.arms()]
    cells = [c if c["arm"] != "limit-2^18"
             else _cell("c", "limit-2^18", 5.0, 0, 0, outcome="censored") for c in cells]
    row = cp.decision(_record(cells))["arms"]["limit-2^18"]
    assert row["worst_time_ratio"] == float("inf") and row["recommend"] is False


def test_no_recommendation_without_a_case_whose_cache_outgrows_the_limit():
    cells = [_cell("c", arm, 0.001, 28, 2048) for arm in cp.arms()]
    assert not any(row["recommend"] for row in cp.decision(_record(cells))["arms"].values())


def test_the_a_a_arm_widens_the_worst_case_bound():
    cells = [_cell("c", arm, 1.0, 500, 1 << 25) for arm in cp.arms()]
    cells = [c if c["arm"] != "lossless_aa" else _cell("c", "lossless_aa", 1.3, 500, 1 << 25)
             for c in cells]
    assert cp.decision(_record(cells))["worst_bound"] == pytest.approx(1.3)


@pytest.mark.native
def test_a_bounded_cache_gives_the_same_verdict_in_process():
    lossless = cp.trial("cuccaro-variant-n8-seed19-mutant", None, "identity", 30.0, 4_000_000)
    bounded = cp.trial("cuccaro-variant-n8-seed19-mutant", 1 << 10, "identity", 30.0, 4_000_000)
    assert lossless["outcome"] == bounded["outcome"] == "different"
    assert bounded["cache_capacity"] <= 1 << 10 < lossless["cache_capacity"]
    with pytest.raises(StopIteration):
        cp._pair("no-such-pair")


def test_the_evidence_page_is_regenerated_from_its_checksummed_record():
    import gzip
    import hashlib
    import json
    from pathlib import Path

    evidence = Path(__file__).resolve().parents[1] / "docs" / "evidence"
    record_path = evidence / "data" / "2026-11-30-cache-pareto" / "cache-pareto.json.gz"
    sums = dict(reversed(line.split()) for line in
                (record_path.parent / "SHA256SUMS").read_text("utf-8").splitlines() if line)
    packed = record_path.read_bytes()
    assert hashlib.sha256(packed).hexdigest() == sums[record_path.name]
    text = gzip.decompress(packed).decode("utf-8")
    assert "/home/" not in text and "/tmp/" not in text and "/root" not in text
    record = json.loads(text)
    assert record["receipt"]["git_dirty"] is False
    configuration = record["configuration"]
    assert configuration["repetitions"] == 15 and configuration["orders"] == ["identity", "auto"]
    assert configuration["grid"] == list(cp.GRID) and configuration["rule"] == cp.RULE
    assert len({cell["id"] for cell in record["cells"]}) == 45
    assert len(record["cells"]) == 45 * 2 * len(cp.arms())
    assert all(len(cell["trials"]) == 15 for cell in record["cells"])
    page = (evidence / "2026-11-30-cache-pareto.md").read_text("utf-8")
    start, end = "<!-- cache-pareto:report -->\n", "<!-- /cache-pareto:report -->"
    block = page.split(start, 1)[1].split(end, 1)[0].strip()
    assert block == cp.report(record).strip()
    for order in ("identity", "auto"):
        assert not any(row["recommend"] for row in cp.decision(record, order)["arms"].values())
