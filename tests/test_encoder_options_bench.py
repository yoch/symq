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


def test_the_recorded_run_and_its_published_page_agree():
    import hashlib
    import json
    from pathlib import Path

    from benchmarks import encoder_options

    evidence = Path(__file__).resolve().parents[1] / "docs" / "evidence"
    record_path = evidence / "data" / "2026-11-29-encoder-options" / "encoder-options.json.gz"
    sums = dict(reversed(line.split()) for line in
                (record_path.parent / "SHA256SUMS").read_text("utf-8").splitlines() if line)
    assert hashlib.sha256(record_path.read_bytes()).hexdigest() == sums[record_path.name]
    record = encoder_options.load_record(record_path)
    text = json.dumps(record)
    assert '": "/' not in text and "/home/" not in text and "/tmp/" not in text
    assert record["receipt"]["git_dirty"] is False and record["repetitions"] == 15
    assert all(c["verdict"] == c["expected"] for c in record["cases"] if c["expected"])
    page = (evidence / "2026-11-29-encoder-options.md").read_text("utf-8")

    def block(name):
        start = f"<!-- encoder-options:{name} -->\n"
        return page.split(start, 1)[1].split(f"<!-- /encoder-options:{name} -->", 1)[0].strip()

    assert block("decision") == (encoder_options.decision_table(record) + "\n\n"
                                 + encoder_options.effects_table(record)).strip()
    assert block("sizes") == encoder_options.size_table(record).strip()
    assert block("targeted") == encoder_options.targeted_summary(record).strip()
    assert all(row["stop_rule_reading"] == "does not meet"
               for arm, row in record["summary"].items() if arm != "default")


def test_a_censored_option_never_reads_as_meeting_the_rule():
    def case(arm_outcome):
        def samples(outcome, seconds):
            return [{"repetition": 0, "outcome": outcome, "total_seconds": seconds}]
        arms = [{"arm": arm, "variables": 1, "clauses": 1,
                 "samples": samples("equivalent", 1.0) if arm != "kary"
                 else samples(arm_outcome, 0.1)} for arm in bench.ARMS]
        return {"id": "c", "verdict": "equivalent", "arms": arms}

    _, summary = bench.derived({"cases": [case("inconclusive")]})
    assert summary["kary"]["censored_where_default_decided"] == 1
    assert summary["kary"]["stop_rule_reading"] == "does not meet"
    _, fast = bench.derived({"cases": [case("equivalent")]})
    assert fast["kary"]["stop_rule_reading"] == "meets"  # decided, 10x faster, nothing censored
    assert "-" in bench.decision_table({"cases": [{"id": "c", "verdict": "equivalent", "arms": [
        {"arm": arm, "variables": 1, "clauses": 1, "samples": [
            {"repetition": 0, "outcome": "inconclusive", "total_seconds": 1.0}]}
        for arm in bench.ARMS]}]})
