"""Lot P1: bounded exact escalation (``symq.labs.escalation``).

The escalation may only change the cost of a check, never its verdict: every outcome is checked
against ``check_sat_equivalence`` and exhaustive execution, every witness is replayed, and the
stage that decides follows the frozen policy.
"""
from __future__ import annotations

import random

import pytest

from symq import Budget, Circuit
from symq.generators import equivalent_variant, mutate, random_circuit
from symq.labs import escalation as esc
from symq.sat import Contract, check_sat_equivalence

pytestmark = pytest.mark.sat


def _exhaustive_equivalent(left: Circuit, right: Circuit) -> bool:
    return all(left.run(x) == right.run(x) for x in range(1 << left.width))


def test_the_frozen_policy_is_the_one_declared_in_the_amendment():
    assert esc.FROZEN == esc.Policy(prepass_min_gates=150, prepass_lanes=1024,
                                    zdd_max_nodes=1_000_000, zdd_max_seconds=0.25,
                                    zdd_order="auto")
    with pytest.raises(ValueError):
        esc.Policy(zdd_max_nodes=0)
    with pytest.raises(ValueError):
        esc.Policy(zdd_max_seconds=0)


@pytest.mark.native
def test_verdicts_agree_with_sat_and_exhaustive_execution():
    rng = random.Random(11)
    deciders = set()
    for _ in range(120):
        width = rng.randrange(2, 11)
        left = random_circuit(width, rng.randrange(1, 90), rng, max_controls=min(3, width - 1))
        right = (equivalent_variant(left, rng, steps=30) if rng.random() < 0.5
                 else mutate(left, rng)[0])
        result = esc.verify_escalating(left, right, budget=Budget(max_seconds=30.0))
        assert result.outcome == check_sat_equivalence(left, right).outcome
        assert result.equivalent is _exhaustive_equivalent(left, right)
        if result.outcome == "different":
            assert left.run(result.witness) != right.run(result.witness)
        deciders.add(result.decided_by)
    assert {"zdd", "prepass"} <= deciders


def test_contracts_skip_the_full_observation_stages():
    rng = random.Random(12)
    for _ in range(60):
        width = rng.randrange(3, 9)
        left = random_circuit(width, rng.randrange(1, 30), rng, max_controls=min(3, width - 1))
        right = mutate(left, rng)[0] if rng.random() < 0.5 else equivalent_variant(left, rng)
        contract = Contract(input_constants={0: rng.randrange(2)},
                            observed_outputs=tuple(range(1, width)))
        result = esc.verify_escalating(left, right, contract, Budget(max_seconds=30.0))
        assert result.outcome == check_sat_equivalence(left, right, contract).outcome
        names = {stage.name: stage.action for stage in result.stages}
        assert names["linear"] == "skipped" and names.get("zdd") in ("skipped", None)


def test_small_pairs_skip_the_prepass_and_linear_circuits_stop_at_linear():
    left = Circuit(4).cx(0, 1).x(2).cx(1, 3)
    right = Circuit(4).x(2).cx(0, 1).cx(1, 3)
    result = esc.verify_escalating(left, right)
    assert result.outcome == "equivalent" and result.decided_by == "linear"
    assert result.stages[0].name == "prepass" and result.stages[0].action == "skipped"
    mutant = esc.verify_escalating(left, Circuit(4).cx(0, 1).x(2))
    assert mutant.outcome == "different" and mutant.decided_by == "linear"
    assert left.run(mutant.witness) != Circuit(4).cx(0, 1).x(2).run(mutant.witness)


@pytest.mark.native
def test_an_exploding_diagram_hands_over_to_sat():
    rng = random.Random(32)
    left = random_circuit(20, 120, rng, max_controls=3)
    right = equivalent_variant(left, rng, steps=480, max_controls=3)
    tight = esc.Policy(zdd_max_nodes=2_000, zdd_max_seconds=0.25)
    result = esc.verify_escalating(left, right, budget=Budget(max_seconds=30.0), policy=tight)
    actions = {stage.name: stage.action for stage in result.stages}
    assert actions["zdd"] == "handed_over" and result.decided_by == "sat"
    assert result.outcome == "equivalent"


def test_invalid_inputs_raise_before_any_budget_is_read():
    expired = Budget(absolute_deadline=0.0)
    left = Circuit(3).cx(0, 1)
    with pytest.raises(ValueError):
        esc.verify_escalating(left, Circuit(4), budget=expired)
    with pytest.raises(ValueError, match="observes nothing"):
        esc.verify_escalating(left, left, Contract(observed_outputs=()), expired)
    with pytest.raises(TypeError):
        esc.verify_escalating(left, left, policy="fast")


def test_an_expired_deadline_is_inconclusive_never_a_verdict():
    left = Circuit(20)
    for i in range(400):
        left.ccx(i % 18, (i + 1) % 18, 19)
    result = esc.verify_escalating(left, left, budget=Budget(absolute_deadline=0.0))
    assert result.outcome == "inconclusive" and result.decided_by is None


def _record(times: dict[str, dict[str, float]], partition="development"):
    cells = [{"id": pair, "strategy": strategy, "expected": "equivalent",
              "trials": [{"outcome": "equivalent", "seconds": seconds, "decided_by": None}]}
             for strategy, per_pair in times.items() for pair, seconds in per_pair.items()]
    return {"configuration": {"seconds": 5.0, "partition": partition}, "cells": cells}


def test_the_regret_rule_needs_both_a_lower_maximum_and_no_higher_median():
    from benchmarks import escalation as bench

    good = {"p1": {"a": 1.0, "b": 1.0}, "p1_aa": {"a": 1.0, "b": 1.0},
            "sat": {"a": 1.0, "b": 9.0}, "zdd_identity": {"a": 9.0, "b": 1.0},
            "zdd_auto": {"a": 3.0, "b": 3.0}}
    assert bench.decision(_record(good))["adopt"] is True
    tie = dict(good, zdd_auto={"a": 1.0, "b": 1.0})  # a baseline as good as P1: max not lower
    assert bench.decision(_record(tie))["adopt"] is False


def test_a_censored_trial_counts_as_the_full_budget():
    from benchmarks import escalation as bench

    cell = {"trials": [{"outcome": "inconclusive", "seconds": 0.5},
                       {"outcome": "inconclusive", "seconds": 0.5},
                       {"outcome": "equivalent", "seconds": 0.1}]}
    assert bench._time(cell, 5.0) == 5.0


def test_the_holdout_needs_the_explicit_flag():
    from benchmarks import escalation as bench

    with pytest.raises(SystemExit) as raised:
        bench.main(["--partition", "holdout", "--repetitions", "1"])
    assert raised.value.code == 2


def test_the_evidence_page_is_regenerated_from_its_checksummed_records():
    import hashlib
    import json
    from dataclasses import asdict
    from pathlib import Path

    from benchmarks import escalation as bench
    from benchmarks import perf_families

    evidence = Path(__file__).resolve().parents[1] / "docs" / "evidence"
    folder = evidence / "data" / "2026-11-30-escalation"
    sums = dict(reversed(line.split()) for line in
                (folder / "SHA256SUMS").read_text("utf-8").splitlines() if line)
    page = (evidence / "2026-11-30-escalation.md").read_text("utf-8")
    declared = perf_families.load_manifest()["pairs"]
    commits = set()
    for partition in ("holdout", "development"):
        path = folder / f"escalation-{partition}.json"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == sums[path.name]
        text = path.read_text("utf-8")
        assert "/home/" not in text and "/tmp/" not in text and "/root" not in text
        record = json.loads(text)
        assert record["receipt"]["git_dirty"] is False
        commits.add(record["receipt"]["git_commit"])
        configuration = record["configuration"]
        assert configuration["partition"] == partition and configuration["repetitions"] == 15
        assert configuration["policy"] == asdict(esc.FROZEN)
        assert ({cell["id"] for cell in record["cells"]}
                == {pair["id"] for pair in declared if pair["partition"] == partition})
        start, end = f"<!-- escalation:{partition} -->\n", f"<!-- /escalation:{partition} -->"
        block = page.split(start, 1)[1].split(end, 1)[0].strip()
        assert block == bench.report(record).strip()
        assert bench.decision(record)["adopt"] is False
    assert len(commits) == 1  # both runs measured the same policy commit
