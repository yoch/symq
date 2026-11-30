# Native `product_rec` unequal-level branches: paired run and stop rule — 2026-11-30

Lot Z1 of the [performance roadmap](https://github.com/yoch/symq/pull/302). The change replaces
the four-way recursion of the native `product_rec` on unequal levels by its two non-trivial
products. Results, node ids, the cache and `misses` are identical to the base build: see
`tests/test_native_product_branches.py`. This page measures whether the change is faster.
**The stop rule is not met.**

## Record and protocol

- **Record:** the 15 rounds as written by `benchmarks/quick.py`, packed in
  [`data/2026-11-30-z1-product-branches/z1-rounds.tar.gz`](data/2026-11-30-z1-product-branches/z1-rounds.tar.gz).
  Its SHA-256 is in [`data/2026-11-30-z1-product-branches/SHA256SUMS`](data/2026-11-30-z1-product-branches/SHA256SUMS).
- **Builds**, both with native ABI 6:
  - base: `main` at `4c7bb2ec99824f9c26c4add035ad1e5894fc14de`, clean, binary SHA-256
    `5f4a27b5ce39…`;
  - head: `680e92b84a3cacc10d15a22787f323042f30c47d`, clean, binary SHA-256 `d2ff9dae5792…`.

  Each was built in its own worktree with `tools/build_native.py --require`.
- **Machine:** CPython 3.13.18, Intel Xeon @ 2.10 GHz, 4 CPUs, 16 GiB.
- **Run:** 2026-11-30, 03:10:32 to 03:50:16 UTC. It ran in a serial series after the S3 and S4
  runs, with no other measurement or test running.
- **Command:** `bash benchmarks/z1_rounds.sh HEAD BASE OUT 15 5 dev synthetic`. Each
  `python -m benchmarks.quick --backends zdd-native --repetitions 5` call runs from the head
  tree; only `PYTHONPATH` selects the build.
- **Rounds:** each round has three arms, base, head and base again (the A/A arm), in an order
  rotated every round. Over the 15 rounds, each arm takes each position 5 times.
- **Corpus:** as declared on the plan before the run (commit `c2284d5`):
  - the `dev` and `synthetic` splits of the QCEC manifest, `simulate` workload, 5 s timeout;
  - the `holdout` and `extension` splits are reserved and were not run.
- **Pooling:** for each cell and side, the minimum over rounds of the per-round median, as in
  `benchmarks.paired.ratios`. A cell not `ok` in every record is left out of the rule.

The rule has two parts:
- the median gain must be at least 5 %, that is, a median head/base ratio of at most 0.95;
- no cell may be slower, that is, above max(1.10, the worst A/A ratio).

## Outcome

The block below is `benchmarks.z1_decision.report` of the packed rounds.
`tests/test_z1_decision.py` unpacks them, regenerates the block and checks the archive's
checksum.

<!-- z1:decision -->
zdd-native simulate: 9 cells, 15 A/B and 15 A/A round(s), splits dev, synthetic

| Split | Circuit | A/B ratio (head/base) | A/A ratio |
| --- | --- | --- | --- |
| dev | c2_181 | 1.117 | 0.988 |
| dev | mod5adder_306 | 1.045 | 1.056 |
| dev | rd73_312 | 1.017 | 1.096 |
| dev | rd84_313 | 0.958 | 1.014 |
| dev | sym9_317 | 1.012 | 0.993 |
| synthetic | cuccaro_16 | 1.091 | 1.079 |
| synthetic | cuccaro_8 | 0.962 | 1.071 |
| synthetic | random_14x60_1 | 1.026 | 1.034 |
| synthetic | random_14x60_2 | 1.002 | 1.039 |

median ratio 1.017, median gain -1.7 % (needs >= 5 %): not met
worst A/A ratio 1.096, slower bound 1.100, slower cells 1 (dev/c2_181): not met
geometric mean 1.024, best 0.958, worst 1.117 (information)
Z1 stop rule: NOT MET
<!-- /z1:decision -->

**Failure cases.** Three synthetic cells are left out of the rule because they were not `ok` in
every record:
- `cuccaro_24` and `random_14x90_1` reach the 5 s limit in all 60 of their records, in every
  arm;
- `random_14x90_2` reaches it in 6 of its 60 records.

## Reading

- **No gain.** The median head/base ratio is 1.017, against at most 0.95 required, and the
  geometric mean is 1.024.
- **The A/A arm shows the noise.** Its ratios range from 0.988 to 1.096, so the observed spread
  of the A/B ratios (0.958–1.117) is of the same order. `c2_181` is a 0.4 ms cell.
- **The result matches the hypothesis the roadmap recorded.** The roadmap expected a small
  effect: the calls the change removes returned at their first zero test, before any cache
  lookup or allocation. Whatever they cost is below what this protocol can resolve.

## Consequence

The roadmap's rule says "otherwise abandon". The change should not be merged for speed. Its
tests stay valid as a characterization of the old and new recursions, should a later change of
`product_rec` need them. Closing the PR is the maintainer's decision.

## Limitations

- **Scope:** one machine, one run, nine cells. Most cells run in under a few milliseconds.
- **Not measured:** the `holdout` and `extension` splits, and workloads other than `simulate`.
