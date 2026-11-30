"""Lot R1: bit-parallel simulation and the refutation pre-pass (``symq.labs.bit_parallel``).

The oracles share no code with the pre-pass: ``Circuit.run`` lane by lane, the ``truthtable``
backend on exhaustive lanes, and exhaustive contract-aware comparison for small widths. The
pre-pass may only ever report ``different`` with a replayed witness; it never reports
equivalence, and a lane that differs without a confirming replay must raise.
"""
from __future__ import annotations

import random

import pytest

from symq import Budget, Circuit
from symq.backends import simulate
from symq.backends.truthtable import TruthTableAlgebra
from symq.errors import InternalInconsistency, ResourceLimitExceeded
from symq.generators import equivalent_variant, mutate, random_circuit
from symq.labs import bit_parallel as bp
from symq.sat import Contract
from symq.sat.assumptions import And, Eq, Not, Var, Xor


def _exhaustive(left: Circuit, right: Circuit, contract: Contract) -> bool:
    """True when some legal input distinguishes the circuits under ``contract``."""
    from symq.sat.assumptions import evaluate
    from symq.sat.miter import observed_pairs

    for x in range(1 << left.width):
        if any(((x >> w) & 1) != v for w, v in contract.input_constants.items()):
            continue
        if contract.assumption is not None and not evaluate(
                contract.assumption, {f"x.{w}": (x >> w) & 1 for w in range(left.width)}):
            continue
        a, b = left.run(x), right.run(x)
        if any(((a >> lw) & 1) != ((b >> rw) & 1) for lw, rw in observed_pairs(contract, left.width)):
            return True
        if any(((a >> w) & 1) != ((x >> w) & 1) or ((b >> w) & 1) != ((x >> w) & 1)
               for w in contract.restored_wires):
            return True
    return False


def _random_contract(width: int, rng: random.Random) -> Contract:
    wires = list(range(width))
    rng.shuffle(wires)
    constants = {w: rng.randrange(2) for w in wires[:rng.randrange(0, 3)]}
    kind = rng.randrange(4)
    if kind == 0:
        return Contract(input_constants=constants)
    if kind == 1:
        observed = tuple(sorted(rng.sample(range(width), rng.randrange(1, width + 1))))
        return Contract(input_constants=constants, observed_outputs=observed)
    if kind == 2:
        restored = tuple(sorted(rng.sample(range(width), rng.randrange(1, max(2, width // 2)))))
        observed = tuple(w for w in range(width) if w not in restored)
        return Contract(input_constants=constants, observed_outputs=observed or None,
                        restored_wires=restored)
    a, b, c = rng.sample(range(width), 3)
    assumption = Eq(Var(f"x.{a}"), Xor(Var(f"x.{b}"), Not(And(Var(f"x.{c}"), Var(f"x.{a}")))))
    return Contract(input_constants=constants, assumption=assumption)


def test_every_lane_matches_scalar_execution():
    rng = random.Random(1)
    for _ in range(60):
        width = rng.randrange(1, 12)
        circuit = random_circuit(width, rng.randrange(0, 40), rng, max_controls=min(4, width - 1))
        lanes = rng.randrange(1, 200)
        inputs = [rng.getrandbits(width) for _ in range(lanes)]
        outputs = bp.simulate_words(circuit, bp.pack(inputs, width), lanes)
        for lane, value in enumerate(inputs):
            assert bp.lane_assignment(outputs, lane) == circuit.run(value)


def test_exhaustive_lanes_reproduce_the_truth_table_backend():
    rng = random.Random(2)
    for _ in range(25):
        width = rng.randrange(1, 9)
        circuit = random_circuit(width, rng.randrange(1, 30), rng, max_controls=min(3, width - 1))
        lanes = 1 << width
        words = bp.pack(list(range(lanes)), width)
        assert bp.simulate_words(circuit, words, lanes) == list(
            simulate(circuit, TruthTableAlgebra(width)))


def test_assumption_masks_match_scalar_evaluation():
    from symq.sat.assumptions import evaluate

    rng = random.Random(3)
    width, lanes = 5, 1 << 5
    words = bp.pack(list(range(lanes)), width)
    full = (1 << lanes) - 1
    for _ in range(40):
        contract = _random_contract(width, rng)
        if contract.assumption is None:
            continue
        mask = bp.assumption_mask(contract.assumption, words, full)
        for x in range(lanes):
            expected = evaluate(contract.assumption, {f"x.{w}": (x >> w) & 1 for w in range(width)})
            assert bool((mask >> x) & 1) == expected


def _reference_structured(width: int, budget: int) -> list[int]:
    """Lane-by-lane construction of the documented deterministic lane order."""
    from itertools import combinations

    full = (1 << width) - 1
    singles = [1 << wire for wire in range(width)]
    lanes = [0, full, *singles, *(full ^ v for v in singles)]
    pairs = list(combinations(range(width), 2))[:max(0, (budget - 2 - 2 * width) // 2)]
    lanes += [(1 << a) | (1 << b) for a, b in pairs]
    lanes += [full ^ ((1 << a) | (1 << b)) for a, b in pairs]
    return lanes[:budget]


def test_transposed_structured_lanes_match_a_lane_by_lane_construction():
    for width in (1, 2, 3, 5, 8, 13, 24):
        for budget in (1, 2, 3, 7, 2 * width + 2, 2 * width + 9, 512):
            words, used = bp.structured_words(width, budget)
            expected = _reference_structured(width, budget)
            assert used == len(expected)
            assert [bp.lane_assignment(words, lane) for lane in range(used)] == expected
            assert all(word >> used == 0 for word in words)


def test_constants_are_forced_in_every_lane_and_structured_lanes_come_first():
    words = bp.input_words(6, 64, 0, 7, {1: 1, 4: 0})
    full = (1 << 64) - 1
    assert words[1] == full and words[4] == 0
    first = [bp.lane_assignment(words, lane) for lane in range(8)]
    assert first[0] & ~0b10 == 0 and first[1] | 0b10000 == 0b111111


def test_witnesses_are_replayed_and_agree_with_exhaustive_search():
    rng = random.Random(4)
    found = missed = 0
    for _ in range(150):
        width = rng.randrange(3, 9)
        left = random_circuit(width, rng.randrange(1, 25), rng, max_controls=min(3, width - 1))
        right = (equivalent_variant(left, rng, steps=10, max_controls=2) if rng.random() < 0.4
                 else mutate(left, rng)[0])
        contract = _random_contract(width, rng)
        truth = _exhaustive(left, right, contract)
        result = bp.refute(left, right, contract, lanes=1 << width, seed=rng.randrange(100))
        # With every input present as a lane, the pre-pass is exhaustive on legal inputs.
        assert (result.outcome == "different") is truth
        if result.outcome == "different":
            found += 1
            assert bp._replay(left, right, contract, result.witness) == result.first_differing_output
        small = bp.refute(left, right, contract, lanes=4, seed=1)
        assert small.outcome in ("different", "no_difference_found")
        if small.outcome == "different":
            assert truth
        elif truth:
            missed += 1
    assert found > 40 and missed > 0


def test_never_claims_equivalence():
    rng = random.Random(5)
    for _ in range(30):
        width = rng.randrange(2, 14)
        left = random_circuit(width, 30, rng, max_controls=min(3, width - 1))
        right = equivalent_variant(left, rng, steps=20, max_controls=3)
        result = bp.refute(left, right, lanes=256, rounds=2, seed=3)
        assert result.outcome == "no_difference_found" and result.witness is None
        assert result.lanes == 512


def test_a_wide_mcx_inserted_first_is_caught_by_the_all_one_lane():
    rng = random.Random(6)
    for width in (12, 24, 48, 64, 100):
        left = random_circuit(width, 80, rng, max_controls=3)
        right = Circuit(width).mcx(*range(width))
        for gate in left.gates:
            right.append(gate.name, *gate.qubits)
        result = bp.refute(left, right, lanes=64, seed=0)
        assert result.outcome == "different"


def test_rare_differences_can_be_missed_and_are_then_not_a_verdict():
    # Wire 26 flips only when wires 0..11 are 0 and wires 12..24 are 1: no structured lane has
    # that shape, and a random lane has it with probability 2**-25.
    width = 30
    left = Circuit(width)
    right = Circuit(width)
    for wire in range(12):
        right.x(wire)
    right.mcx(*range(25), 26)
    for wire in range(12):
        right.x(wire)
    result = bp.refute(left, right, lanes=128, seed=0)
    assert result.outcome == "no_difference_found"
    witness = sum(1 << w for w in range(12, 25))
    assert left.run(witness) != right.run(witness)


def test_a_lane_that_does_not_replay_raises(monkeypatch):
    left = Circuit(4).cx(0, 1)
    right = Circuit(4).cx(0, 1)

    calls = []

    def broken(circuit, state, full, guard):
        if not calls:
            state[2] ^= 1  # a fake difference in lane 0 of the left circuit only
        calls.append(circuit)
        return state

    monkeypatch.setattr(bp, "_simulate", broken)
    with pytest.raises(InternalInconsistency):
        bp.refute(left, right, lanes=8)


def test_validation_and_deadlines():
    left = Circuit(3).cx(0, 1)
    with pytest.raises(ValueError):
        bp.refute(left, Circuit(4), lanes=8)
    with pytest.raises(ValueError):
        bp.refute(left, left, lanes=0)
    with pytest.raises(ValueError, match="observes nothing"):
        bp.refute(left, left, Contract(observed_outputs=()))
    with pytest.raises(ValueError):
        bp.simulate_words(left, [1 << 9, 0, 0], 8)
    big = Circuit(20)
    for i in range(20000):
        big.cx(i % 19, 19)
    with pytest.raises(ResourceLimitExceeded):
        bp.refute(big, big, lanes=8, budget=Budget(max_seconds=1e-6))


@pytest.mark.sat
def test_refute_then_sat_agrees_with_the_miter():
    from symq.sat import check_sat_equivalence

    rng = random.Random(7)
    engines = set()
    for _ in range(80):
        width = rng.randrange(3, 10)
        left = random_circuit(width, rng.randrange(1, 30), rng, max_controls=min(3, width - 1))
        right = (equivalent_variant(left, rng, steps=10) if rng.random() < 0.5
                 else mutate(left, rng)[0])
        contract = _random_contract(width, rng)
        combined = bp.refute_then_sat(left, right, contract, lanes=64, seed=2)
        reference = check_sat_equivalence(left, right, contract)
        assert combined.outcome == reference.outcome
        if combined.outcome == "different":
            assert combined.witness_checked
            bp._replay(left, right, contract, combined.witness)
        engines.add(combined.solver)
    assert bp.ENGINE in engines and len(engines) == 2


@pytest.mark.sat
def test_refute_then_sat_shares_the_deadline():
    big = Circuit(20)
    for i in range(20000):
        big.cx(i % 19, 19)
    verdict = bp.refute_then_sat(big, big, budget=Budget(max_seconds=1e-6), lanes=8)
    assert verdict.outcome == "inconclusive"


@pytest.mark.native
def test_refute_then_check_agrees_with_check_equivalence():
    from symq import check_equivalence

    rng = random.Random(8)
    for _ in range(60):
        width = rng.randrange(2, 12)
        left = random_circuit(width, rng.randrange(1, 30), rng, max_controls=min(3, width - 1))
        right = (equivalent_variant(left, rng, steps=10) if rng.random() < 0.5
                 else mutate(left, rng)[0])
        combined = bp.refute_then_check(left, right, lanes=32, seed=1)
        reference = check_equivalence(left, right, backend="zdd-native")
        assert combined.equivalent is reference.equivalent
        if not combined.equivalent:
            assert left.run(combined.witness) != right.run(combined.witness)
            assert ((left.run(combined.witness) ^ right.run(combined.witness))
                    >> combined.output) & 1


@pytest.mark.sat
@pytest.mark.native
def test_paired_benchmark_records_labels_and_applies_the_stop_rule():
    from benchmarks import refutation_prepass as rp

    only = ("mcx-cascade-seed29-width8-equiv", "mcx-cascade-seed29-width8-mutant")
    record = rp.run(repetitions=1, seconds=10.0, max_nodes=1_000_000, lanes=64, seed=1,
                    engines=rp.ENGINES, only=only, progress=False)
    assert {(c["id"], c["engine"]) for c in record["cells"]} == {
        (i, e) for i in only for e in rp.ENGINES}
    mutant = next(c for c in record["cells"] if c["kind"] == "mutant" and c["engine"] == "sat")
    assert mutant["prepass"][0]["answered_by"] == "bit-parallel"
    assert "stop rule" in rp.report(record)

    def cell(expected, alone, prepass):
        return {"id": "x", "engine": "sat", "expected": expected,
                "alone": [{"outcome": expected, "seconds": alone, "answered_by": "sat"}],
                "prepass": [{"outcome": expected, "seconds": prepass, "answered_by": "sat"}]}

    synthetic = {"configuration": {"engines": ["sat"]},
                 "cells": [cell("different", 1.0, 0.5), cell("equivalent", 1.0, 1.04)]}
    assert rp.decision(synthetic)["sat"]["adopt"] is True
    synthetic["cells"].append(cell("equivalent", 1.0, 1.2))
    assert rp.decision(synthetic)["sat"]["adopt"] is False
    censored = {"configuration": {"engines": ["sat"]}, "cells": [
        {"id": "y", "engine": "sat", "expected": "different",
         "alone": [{"outcome": "censored:time", "seconds": 5.0, "answered_by": "sat"}],
         "prepass": [{"outcome": "different", "seconds": 0.1, "answered_by": "bit-parallel"}]}]}
    assert rp.decision(censored)["sat"]["rescued"] == 1
    assert rp.decision(censored)["sat"]["adopt"] is False


def test_the_recorded_run_and_its_published_page_agree():
    import hashlib
    import json
    from pathlib import Path

    from benchmarks import refutation_prepass as rp

    evidence = Path(__file__).resolve().parents[1] / "docs" / "evidence"
    record_path = evidence / "data" / "2026-11-29" / "refutation-prepass.json"
    sums = dict(reversed(line.split()) for line in
                (record_path.parent / "SHA256SUMS").read_text("utf-8").splitlines() if line)
    assert hashlib.sha256(record_path.read_bytes()).hexdigest() == sums[record_path.name]
    record = json.loads(record_path.read_text("utf-8"))
    assert record["receipt"]["git_dirty"] is False
    assert record["configuration"]["repetitions"] == 15
    assert record["configuration"]["stop_rule"] == rp.STOP_RULE
    text = (evidence / "2026-11-29-refutation-prepass.md").read_text("utf-8")

    def block(name):
        start = f"<!-- refutation-prepass:{name} -->\n"
        return text.split(start, 1)[1].split(f"<!-- /refutation-prepass:{name} -->", 1)[0].strip()

    assert block("summary") == rp.evidence(record).strip()
    assert block("tables") == rp.report(record).strip()
    assert not any(entry["adopt"] for entry in rp.decision(record).values())


@pytest.mark.sat
def test_invalid_inputs_raise_before_any_budget_is_read():
    expired = Budget(absolute_deadline=0.0)
    left = Circuit(3).cx(0, 1)
    with pytest.raises(ValueError, match="observes nothing"):
        bp.refute_then_sat(left, left, Contract(observed_outputs=()), expired)
    with pytest.raises(ValueError):
        bp.refute_then_check(left, Circuit(4), budget=expired)


@pytest.mark.sat
def test_a_refutation_completed_after_the_deadline_is_inconclusive(monkeypatch):
    import time as real_time

    left = Circuit(4)
    right = Circuit(4).x(0)
    original = bp.refute

    def slow(*args, **kwargs):
        found = original(*args, **kwargs)
        real_time.sleep(0.05)
        return found

    monkeypatch.setattr(bp, "refute", slow)
    verdict = bp.refute_then_sat(left, right, budget=Budget(max_seconds=0.02, max_nodes=10))
    assert verdict.outcome == "inconclusive" and verdict.ignored_limits == ("max_nodes",)


def test_a_censored_prepass_arm_fails_the_bound_instead_of_vanishing():
    from benchmarks import refutation_prepass as rp

    def trial(outcome, seconds, by="sat"):
        return {"outcome": outcome, "seconds": seconds, "answered_by": by}

    cells = [{"id": "d", "engine": "sat", "expected": "different", "kind": "mutant",
              "alone": [trial("different", 1.0)], "prepass": [trial("different", 0.1, "bit-parallel")]},
             {"id": "e", "engine": "sat", "expected": "equivalent", "kind": "equiv",
              "alone": [trial("equivalent", 1.0)], "prepass": [trial("censored:time", 5.0)]}]
    record = {"configuration": {"engines": ["sat"]}, "cells": cells}
    decision = rp.decision(record)["sat"]
    assert decision["equivalent_worst_ratio"] == float("inf") and decision["adopt"] is False
