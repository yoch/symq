"""Lot M0 of the 2026-11-29 roadmap: frozen generated families and the stage profile harness.

No timing threshold or speedup is asserted. The tests check that the families rebuild to their
frozen digests, that labels are right (by construction, exhaustive evaluation or a replayed
witness), that the holdout stays disjoint and frozen, and that the staged runs follow the same
steps, and reach the same verdicts, as the public calls they decompose.
"""
from __future__ import annotations

import json
import random

import pytest

from benchmarks import perf_families, stage_profile
from symq import Budget
from symq.sat import Contract


@pytest.fixture(scope="module")
def manifest() -> dict:
    return perf_families.load_manifest()


def test_every_pair_rebuilds_to_its_frozen_digests(manifest):
    counts = {partition: sum(1 for _ in perf_families.pairs(partition, manifest=manifest))
              for partition in perf_families.PARTITIONS}
    assert counts == {"development": 36, "holdout": 27}


def test_freeze_is_deterministic(manifest):
    assert perf_families.freeze()["pairs"] == manifest["pairs"]


def test_partitions_are_disjoint_and_each_spec_has_three_pairs(manifest):
    by_spec: dict[tuple, set[str]] = {}
    for entry in manifest["pairs"]:
        key = (entry["family"], json.dumps(entry["parameters"], sort_keys=True))
        by_spec.setdefault(key, set()).add(entry["partition"])
        assert entry["id"].startswith(entry["family"])
    assert all(len(partitions) == 1 for partitions in by_spec.values())
    kinds = {}
    for entry in manifest["pairs"]:
        key = (entry["family"], json.dumps(entry["parameters"], sort_keys=True))
        kinds.setdefault(key, []).append(None if entry["mutation"] is None
                                         else entry["mutation"]["kind"])
    assert all(sorted(k, key=str) == sorted([None, "mutate", "rare_mcx"], key=str)
               for k in kinds.values())
    digests = [(e["left_sha256"], e["right_sha256"]) for e in manifest["pairs"]]
    assert len(set(digests)) == len(digests)


def test_a_changed_generator_is_refused(manifest):
    tampered = json.loads(json.dumps(manifest))
    tampered["pairs"][0]["right_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="frozen digests"):
        list(perf_families.pairs(tampered["pairs"][0]["partition"], manifest=tampered))


def test_small_development_labels_hold_exhaustively(manifest):
    checked = 0
    for pair in perf_families.pairs("development", manifest=manifest):
        if pair.left.width > 12:
            continue
        assert pair.left.equivalent(pair.right) is (pair.expected == "equivalent"), pair.id
        checked += 1
    assert checked >= 9


def test_rare_mutants_differ_on_a_computed_witness_and_only_rarely(manifest):
    for partition in perf_families.PARTITIONS:
        for entry, pair in zip((e for e in manifest["pairs"] if e["partition"] == partition),
                               perf_families.pairs(partition, manifest=manifest)):
            if entry["mutation"] is None or entry["mutation"]["kind"] != "rare_mcx":
                continue
            base = perf_families._base(entry["family"], entry["parameters"])[1]
            witness = perf_families.rare_witness(base, entry["mutation"], random.Random(5))
            assert pair.left.run(witness) != pair.right.run(witness), pair.id
            controls = len(entry["mutation"]["qubits"]) - 1
            assert controls == perf_families.rare_controls(pair.left.width) >= 6


def test_mcx_cascade_is_an_incrementer():
    circuit = perf_families.mcx_cascade(6)
    assert all(circuit.run(x) == (x + 1) % 64 for x in range(64))


def test_holdout_is_refused_without_the_explicit_flag():
    with pytest.raises(SystemExit) as raised:
        stage_profile.main(["--partition", "holdout", "--repetitions", "1"])
    assert raised.value.code == 2


def test_comparative_cases_are_development_only():
    with pytest.raises(ValueError, match="development"):
        stage_profile._cases("comparative", "holdout")


@pytest.mark.sat
@pytest.mark.native
def test_staged_runs_agree_with_the_public_calls(manifest):
    pairs = [p for p in perf_families.pairs("development", manifest=manifest)
             if p.left.width <= 12 and p.family != "random-variant"]
    assert pairs
    for pair in pairs:
        staged = stage_profile.sat_staged(pair.left, pair.right, Contract(), 30.0)
        public = stage_profile.sat_public(pair.left, pair.right, Contract(), 30.0)
        assert staged["outcome"] == public["outcome"] == pair.expected, pair.id
        assert (staged["variables"], staged["clauses"]) == (public["variables"],
                                                            public["clauses"])
        assert set(staged["stages"]) <= set(stage_profile.SAT_STAGES)
        budget = Budget(max_seconds=30.0)
        native = stage_profile.zdd_staged(pair.left, pair.right, budget)
        assert native["outcome"] == pair.expected, pair.id
        assert set(native["stages"]) == set(stage_profile.ZDD_STAGES)
        assert stage_profile.zdd_public(pair.left, pair.right, budget)["outcome"] == pair.expected


@pytest.mark.sat
@pytest.mark.native
def test_timeouts_and_exceeded_budgets_are_censored_not_verdicts(manifest):
    pair = next(p for p in perf_families.pairs("development", manifest=manifest)
                if p.id == "gf2n-impl-n6-equiv")
    record = stage_profile.sat_staged(pair.left, pair.right, Contract(), 1e-4)
    assert record["outcome"] == "timeout"
    tight = stage_profile.zdd_staged(pair.left, pair.right, Budget(max_nodes=8))
    assert tight["outcome"] == "resource_exceeded"


@pytest.mark.sat
@pytest.mark.native
def test_one_repetition_records_every_trial_and_reports():
    only = ("mcx-cascade-seed29-width8-equiv", "mcx-cascade-seed29-width8-rare")
    record = stage_profile.run(source="families", partition="development", repetitions=1,
                               seconds=10.0, max_nodes=1_000_000, seed=3,
                               engines=stage_profile.ENGINES, only=only, progress=False)
    assert {cell["id"] for cell in record["cells"]} == set(only)
    assert all(len(cell["staged"]) == len(cell["public"]) == 1 for cell in record["cells"])
    assert record["configuration"]["only"] == sorted(only)
    text = stage_profile.report(record)
    assert "### `sat`" in text and "### `zdd-native`" in text
    for cell in record["cells"]:
        summary = stage_profile.summarize(cell)
        assert summary["censored"] == 0
        assert stage_profile.dominant(cell, summary) != "censored"
    with pytest.raises(ValueError, match="unknown pair"):
        stage_profile.run(source="families", partition="development", repetitions=1,
                          seconds=1.0, max_nodes=10, seed=0, engines=("sat",),
                          only=("no-such-pair",), progress=False)


EVIDENCE = stage_profile.perf_families.ROOT / "docs" / "evidence"
RECORD = EVIDENCE / "data" / "2026-11-29" / "stage-profile.json"
PAGE = EVIDENCE / "2026-11-29-stage-profile.md"


def _block(text: str, name: str) -> str:
    start, end = f"<!-- stage-profile:{name} -->\n", f"<!-- /stage-profile:{name} -->"
    return text.split(start, 1)[1].split(end, 1)[0].strip()


def test_the_recorded_profile_matches_its_checksum_and_names_a_clean_build():
    import hashlib

    sums = dict(reversed(line.split()) for line in
                (RECORD.parent / "SHA256SUMS").read_text("utf-8").splitlines() if line)
    assert hashlib.sha256(RECORD.read_bytes()).hexdigest() == sums[RECORD.name]
    record = json.loads(RECORD.read_text("utf-8"))
    assert record["receipt"]["git_dirty"] is False and record["receipt"]["git_commit"]
    assert record["configuration"]["partition"] == "development"
    assert record["configuration"]["repetitions"] == 15
    assert all(len(c["staged"]) == len(c["public"]) == 15 for c in record["cells"])


def test_the_published_summary_and_tables_are_regenerated_from_the_record():
    record = json.loads(RECORD.read_text("utf-8"))
    text = PAGE.read_text("utf-8")
    assert _block(text, "summary") == stage_profile.evidence(record).strip()
    assert _block(text, "tables") == stage_profile.report(record).strip()


@pytest.mark.native
def test_a_budget_exhausted_during_the_comparison_is_censored_not_raised(monkeypatch, manifest):
    import symq.equivalence
    from symq.errors import ResourceLimitExceeded

    pair = next(p for p in perf_families.pairs("development", manifest=manifest)
                if p.id == "mcx-cascade-seed29-width8-mutant")

    def exhausted(*args, **kwargs):
        raise ResourceLimitExceeded("nodes", 1, 2)

    monkeypatch.setattr(symq.equivalence, "_compare", exhausted)
    record = stage_profile.zdd_staged(pair.left, pair.right, Budget(max_seconds=10.0))
    assert record["outcome"] == "resource_exceeded" and record["stage"] == "nodes"
    assert "compare" in record["stages"]


def test_the_summary_survives_engines_without_a_decisive_cell():
    censored = {"outcome": "resource_exceeded", "stage": "nodes", "stages": {}, "seconds": 1.0}
    timeout = {"outcome": "timeout", "stage": "solve", "stages": {}, "seconds": 1.0}
    record = {"configuration": {"engines": ["sat", "zdd-native"]}, "cells": [
        {"id": "a", "engine": "zdd-native", "expected": "equivalent", "width": 2,
         "staged": [censored], "public": [censored]},
        {"id": "a", "engine": "sat", "expected": "equivalent", "width": 2,
         "staged": [timeout], "public": [timeout]}]}
    text = stage_profile.evidence(record)
    assert "no decisive cell" in text
    assert "(nodes limit): `a`" in text and "(time limit): `a`" in text


def test_a_holdout_run_must_use_the_family_source():
    with pytest.raises(SystemExit) as raised:
        stage_profile.main(["--partition", "holdout", "--allow-holdout", "--repetitions", "1"])
    assert raised.value.code == 2
