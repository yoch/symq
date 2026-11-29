"""The encoder-options benchmark records what it ran and refuses a wrong verdict.

Only the record's shape and its refusals are checked here, on tiny cases: no time is asserted.
"""
from __future__ import annotations

import pytest

from benchmarks import encoder_options as bench
from symq import Circuit
from symq.sat import Contract

pytestmark = pytest.mark.sat


def _toy(expected: str | None = "equivalent") -> bench.Case:
    def build():
        left = Circuit(5).mcx(0, 1, 2, 4).ccx(0, 1, 3)
        right = Circuit(5).ccx(1, 0, 3).mcx(2, 1, 0, 4)
        return left, right, Contract(input_constants={3: 0}, restored_wires=()), {"toy": True}

    return bench.Case("toy", "toy", build, expected)


def test_a_record_carries_sizes_samples_ratios_and_provenance():
    result = bench.run([_toy()], repetitions=2, seed=5, timeout=30.0, memory=True)
    assert result["kind"] == "symq_encoder_options_bench" and result["repetitions"] == 2
    assert result["receipt"]["source_sha256"] and result["environment"]["python_version"]
    assert result["corpus_splits_read"] == ["qcec:dev", "comparative:development"]
    (record,) = result["cases"]
    assert record["verdict"] == "equivalent" and len(record["input_sha256"]) == 64
    arms = {arm["arm"]: arm for arm in record["arms"]}
    assert list(arms) == list(bench.ARMS)
    assert (arms["reference"]["variables"], arms["reference"]["clauses"]) == (
        arms["default"]["variables"], arms["default"]["clauses"])
    assert arms["fold+sort"]["clauses"] < arms["default"]["clauses"]
    for arm in arms.values():
        assert len(arm["samples"]) == 2 and arm["decided"] == 2
        assert {sample["repetition"] for sample in arm["samples"]} == {0, 1}
        assert len(arm["paired_total_ratios"]) == 2 and arm["peak_python_bytes"] > 0
        if arm["arm"] != "reference":
            assert all(sample["phases"]["encode"] is not None for sample in arm["samples"])
    assert arms["default"]["paired_total_ratios"] == [1.0, 1.0]
    positions = [sorted(sample["position"] for arm in arms.values()
                        for sample in arm["samples"] if sample["repetition"] == repetition)
                 for repetition in (0, 1)]
    assert positions == [list(range(len(bench.ARMS)))] * 2
    assert set(result["summary"]) == set(bench.ARMS)
    assert "toy (equivalent)" in bench.size_table(result)
    assert "| toy | default |" in bench.time_table(result)


def test_the_arm_order_is_seeded():
    def orders(seed: int):
        result = bench.run([_toy()], repetitions=2, seed=seed, timeout=30.0, memory=False)
        return [[sample["position"] for sample in arm["samples"]]
                for arm in result["cases"][0]["arms"]]

    assert orders(11) == orders(11)
    assert orders(11) != orders(12)


def test_a_wrong_declared_expectation_aborts_the_run():
    with pytest.raises(SystemExit, match="wrong verdict"):
        bench.run([_toy("different")], repetitions=1, seed=1, timeout=30.0, memory=False)


@pytest.mark.corpus_bilinear
def test_every_declared_case_builds_a_valid_pair():
    """Building is cheap and untimed: a case that cannot be built must fail here, not mid-run."""
    for case in bench.declared_cases(include_slow=True):
        left, right, contract, provenance = case.build()
        assert type(left) is Circuit and type(right) is Circuit, case.id
        assert left.width == right.width, case.id
        contract.validate(left.width)
        assert provenance, case.id
        assert len(bench._digest(left, right, contract)) == 64


def test_the_declared_cases_read_only_development_corpora():
    cases = bench.declared_cases(include_slow=True)
    assert len({case.id for case in cases}) == len(cases)
    assert {case.id for case in bench.declared_cases()} < {case.id for case in cases}
    qcec = [case for case in cases if case.family == "qcec-dev"]
    assert qcec and all(case.build()[3]["split"] == "dev" for case in qcec[:2])
    families = {case.family for case in cases}
    assert {"adder", "mcx-cascade", "mcx-random", "mcx-ladder", "gf2n", "qcec-dev"} <= families
