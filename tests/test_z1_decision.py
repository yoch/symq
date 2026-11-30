"""``benchmarks.z1_decision`` applies lot Z1's rule to synthetic paired records."""
from __future__ import annotations

import json

import pytest

from benchmarks import z1_decision
from benchmarks.environment import MACHINE_KEYS

BASE = {"git_commit": "base", "git_dirty": False, "source_sha256": "b" * 64,
        "native": {"sha256": "nb", "abi": 6}, "python_sat": "1.0"}
HEAD = {"git_commit": "head", "git_dirty": False, "source_sha256": "h" * 64,
        "native": {"sha256": "nh", "abi": 6}, "python_sat": "1.0"}


def _row(circuit, seconds, *, workload="simulate", backend="zdd-native", status="ok"):
    return {"circuit": circuit, "workload": workload, "backend": backend, "status": status,
            "input_sha256": f"digest-{circuit}-{workload}", "backend_options": {},
            "median_seconds": sorted(seconds)[len(seconds) // 2] if seconds else None,
            "seconds": seconds}


def _record(split, rows, receipt, *, cpu="same"):
    environment = {key: "same" for key in MACHINE_KEYS}
    environment["cpu_model"] = cpu
    return {"schema_version": 2, "kind": "symq_quick_bench", "split": split, "repetitions": 3,
            "timeout_seconds": 5.0, "slow_stop_seconds": 1.0, "backend_options": {},
            "environment": environment, "receipt": dict(receipt), "rows": rows}


def _round(directory, times, *, base=BASE, head=HEAD, split="dev", cpu="same"):
    """``times`` maps a circuit to (base seconds, head seconds) for the simulate workload; one
    equiv cell and one sat cell, which the rule must ignore, are made 10x slower in ``head``."""
    directory.mkdir(parents=True)
    for side, receipt, index in (("base", base, 0), ("head", head, 1)):
        rows = [_row(name, [pair[index]] * 3) for name, pair in times.items()]
        rows.append(_row("ignored", [0.1 * (1 + 9 * index)] * 3, workload="equiv"))
        rows.append(_row("ignored", [0.1 * (1 + 9 * index)] * 3, backend="sat",
                         workload="equiv"))
        (directory / f"{split}-{side}.json").write_text(
            json.dumps(_record(split, rows, receipt, cpu=cpu)), encoding="utf-8")
    return directory


def _arms(tmp_path, ab_times, aa_times, rounds=2, **options):
    ab = [_round(tmp_path / f"r{k}" / "ab", ab_times, **options) for k in range(rounds)]
    aa = [_round(tmp_path / f"r{k}" / "aa", aa_times, head=BASE, **options)
          for k in range(rounds)]
    return ab, aa


def test_a_uniform_gain_without_regression_meets_the_rule(tmp_path):
    ab, aa = _arms(tmp_path, {f"c{i}": (1.0, 0.90) for i in range(5)},
                   {f"c{i}": (1.0, 1.0 + i / 100) for i in range(5)})
    result = z1_decision.decide(ab, aa, ["dev"])
    assert result["cells"] == 5 and result["ab_rounds"] == result["aa_rounds"] == 2
    assert result["median_ratio"] == pytest.approx(0.90)
    assert result["median_gain"] == pytest.approx(0.10)
    assert result["worst_aa_ratio"] == pytest.approx(1.04)
    assert result["slower_bound"] == pytest.approx(1.10)
    assert result["met"] and result["slower"] == []
    assert "Z1 stop rule: MET" in z1_decision.report(result)


def test_the_median_must_gain_five_percent(tmp_path):
    ab, aa = _arms(tmp_path, {f"c{i}": (1.0, 0.96) for i in range(5)},
                   {f"c{i}": (1.0, 1.0) for i in range(5)})
    result = z1_decision.decide(ab, aa, ["dev"])
    assert result["median_gain"] == pytest.approx(0.04)
    assert not result["gain_met"] and result["worst_case_met"] and not result["met"]
    assert "Z1 stop rule: NOT MET" in z1_decision.report(result)


@pytest.mark.parametrize(("aa_worst", "slower"), [(1.05, True), (1.20, False), (1.15, False)])
def test_a_slow_cell_counts_only_above_the_aa_bound(tmp_path, aa_worst, slower):
    """A 1.15 cell is slower under a quiet A/A arm (bound 1.10), not under a noisy one."""
    ab_times = {f"c{i}": (1.0, 0.80) for i in range(4)} | {"slow": (1.0, 1.15)}
    aa_times = {f"c{i}": (1.0, 1.0) for i in range(4)} | {"slow": (1.0, aa_worst)}
    ab, aa = _arms(tmp_path, ab_times, aa_times)
    result = z1_decision.decide(ab, aa, ["dev"])
    assert result["slower_bound"] == pytest.approx(max(1.10, aa_worst))
    assert result["slower"] == ([("dev", "slow")] if slower else [])
    assert result["met"] is not slower
    assert result["gain_met"]


def test_cells_are_pooled_over_rounds_and_splits(tmp_path):
    """Per side, the minimum of the per-round medians; the median runs over every split."""
    ab = [_round(tmp_path / "r0" / "ab", {"a": (1.0, 0.5)}),
          _round(tmp_path / "r1" / "ab", {"a": (0.8, 0.9)})]
    aa = [_round(tmp_path / "r0" / "aa", {"a": (1.0, 1.0)}, head=BASE),
          _round(tmp_path / "r1" / "aa", {"a": (1.0, 1.0)}, head=BASE)]
    for directory, pair, head in ((ab[0], (1.0, 0.9), HEAD), (ab[1], (1.0, 0.9), HEAD),
                                  (aa[0], (1.0, 1.0), BASE), (aa[1], (1.0, 1.0), BASE)):
        for side, receipt, index in (("base", BASE, 0), ("head", head, 1)):
            record = _record("synthetic", [_row("s", [pair[index]] * 3)], receipt)
            (directory / f"synthetic-{side}.json").write_text(json.dumps(record))
    result = z1_decision.decide(ab, aa, ["dev", "synthetic"])
    assert result["ratios"] == {("dev", "a"): pytest.approx(0.5 / 0.8),
                                ("synthetic", "s"): pytest.approx(0.9)}
    assert result["median_ratio"] == pytest.approx((0.5 / 0.8 + 0.9) / 2)


def test_the_aa_arm_must_cover_the_same_cells(tmp_path):
    ab, aa = _arms(tmp_path / "x", {"a": (1.0, 0.9), "b": (1.0, 0.9)}, {"a": (1.0, 1.0)})
    with pytest.raises(ValueError, match="cover exactly"):
        z1_decision.decide(ab, aa, ["dev"])


def test_the_aa_arm_must_measure_the_baseline_twice(tmp_path):
    ab = [_round(tmp_path / "ab", {"a": (1.0, 0.9)})]
    aa = [_round(tmp_path / "aa", {"a": (1.0, 1.0)}, head=HEAD)]
    with pytest.raises(ValueError, match="A/A sides measured different code"):
        z1_decision.decide(ab, aa, ["dev"])
    other = dict(BASE, git_commit="elsewhere")
    aa = [_round(tmp_path / "aa2", {"a": (1.0, 1.0)}, base=other, head=other)]
    with pytest.raises(ValueError, match="one baseline"):
        z1_decision.decide(ab, aa, ["dev"])


def test_all_rounds_must_come_from_one_machine(tmp_path):
    ab = [_round(tmp_path / "ab", {"a": (1.0, 0.9)})]
    aa = [_round(tmp_path / "aa", {"a": (1.0, 1.0)}, head=BASE, cpu="other")]
    with pytest.raises(ValueError, match="different machines"):
        z1_decision.decide(ab, aa, ["dev"])


def test_failed_cells_leave_both_arms(tmp_path):
    """``paired.ratios`` keeps only cells ok in every record; a failure in one arm is refused."""
    ab, aa = _arms(tmp_path, {"a": (1.0, 0.9), "b": (1.0, 0.9)},
                   {"a": (1.0, 1.0), "b": (1.0, 1.0)})
    path = aa[0] / "dev-head.json"
    record = json.loads(path.read_text())
    record["rows"][1] = _row("b", [], status="limit:seconds")
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="cover exactly"):
        z1_decision.decide(ab, aa, ["dev"])


def test_the_command_line_prints_the_decision(tmp_path, capsys):
    ab, aa = _arms(tmp_path, {"a": (1.0, 0.9)}, {"a": (1.0, 1.0)})
    assert z1_decision.main(["--ab", *map(str, ab), "--aa", *map(str, aa), "--split", "dev"]) == 0
    out = capsys.readouterr().out
    assert "| dev | a | 0.900 | 1.000 |" in out and "Z1 stop rule: MET" in out


def test_the_evidence_page_is_regenerated_from_the_checksummed_rounds(tmp_path):
    import hashlib
    import tarfile
    from pathlib import Path

    evidence = Path(__file__).resolve().parents[1] / "docs" / "evidence"
    archive = evidence / "data" / "2026-11-30-z1-product-branches" / "z1-rounds.tar.gz"
    sums = dict(reversed(line.split()) for line in
                (archive.parent / "SHA256SUMS").read_text("utf-8").splitlines() if line)
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == sums[archive.name]
    with tarfile.open(archive) as packed:
        names = packed.getnames()
        assert all((name == "z1" or name.startswith("z1/")) and ".." not in name
                   for name in names)
        safe = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
        packed.extractall(tmp_path, **safe)
    rounds = sorted((tmp_path / "z1").glob("r*"), key=lambda p: int(p.name[1:]))
    assert len(rounds) == 15
    for path in (tmp_path / "z1").rglob("*.json"):
        text = path.read_text("utf-8")
        assert "/home/" not in text and "/tmp/" not in text and "/root" not in text
    result = z1_decision.decide([r / "ab" for r in rounds], [r / "aa" for r in rounds],
                                ["dev", "synthetic"])
    page = (evidence / "2026-11-30-z1-product-branches.md").read_text("utf-8")
    block = page.split("<!-- z1:decision -->\n", 1)[1].split("<!-- /z1:decision -->", 1)[0]
    assert block.strip() == z1_decision.report(result).strip()
    assert result["met"] is False and result["baseline"][1] is False
