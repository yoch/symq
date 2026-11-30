# Bit-parallel refutation pre-pass: paired run and stop rule — 2026-11-29

Lot R1 of the [performance roadmap](https://github.com/yoch/symq/pull/302). This page records
`symq.labs.bit_parallel` ([note](../labs/bit-parallel-refutation.md)) run before each complete
engine, against the engine alone. It then applies the stop rule the roadmap declared before any
measurement. **The rule rejects adoption for both engines.** That negative result is the
outcome of this lot; the rule is not adjusted after the fact.

## Record and protocol

- **Record:** [`data/2026-11-29/refutation-prepass.json`](data/2026-11-29/refutation-prepass.json),
  with its SHA-256 in [`data/2026-11-29/SHA256SUMS`](data/2026-11-29/SHA256SUMS).
- **Measured tree:**
  - commit `dd8809faa01f78dc2e6462c13c623f8f09ec386e`, clean;
  - native core ABI 6, python-sat 1.9.dev25, CPython 3.13.18;
  - the machine of the [M0 stage profile](2026-11-29-stage-profile.md).
- **Run:** 2026-11-29 from 23:40 to 23:52 UTC, immediately after the stage profile, with no
  other process running.
- **Command:** `python -m benchmarks.refutation_prepass --repetitions 15 --output refutation-prepass.json`.
- **Pairs:** the 36 development pairs of `benchmarks/perf_families_manifest.json` (12
  equivalent, 12 `mutate()` mutants, 12 rare-difference mutants). The holdout was not run.
- **Arms:** per engine, two arms:
  - `sat`: `check_sat_equivalence` alone vs `refute_then_sat`;
  - `zdd-native`: `check_equivalence` alone vs `refute_then_check`.

  Both share one 5 s deadline. The pre-pass used 1024 lanes in one round.
- **Repetitions:** one untimed warm-up per cell and arm, then 15 repetitions. Each repetition
  runs every (pair, engine, arm) trial in an order shuffled by seed `2026112902`.
- **Verdicts:** every decisive verdict matched the frozen label.
- **Ratios:** pre-pass median over engine-alone median, per cell, only when every trial of the
  engine alone was decisive. A cell the engine alone never decides but the pre-pass refutes is
  *rescued*: it is counted apart and enters no ratio.

The predeclared stop rule, per engine, is to adopt the pre-pass as a recommended opt-in only if
all three conditions hold:
- median ratio ≤ 0.80 over different pairs;
- median ratio ≤ 1.05 over equivalent pairs;
- worst ratio ≤ 1.10 over equivalent pairs.

## Outcome

The block below is regenerated from the record by `benchmarks.refutation_prepass.evidence`.

<!-- refutation-prepass:summary -->
- `sat`: the pre-pass refuted 23 of 24 different pairs on every trial (11 of 12 rare-difference mutants); 0 pairs the engine alone could not decide within budget were rescued.
  - stop rule: do not adopt (fails: equivalent-pair worst case); worst equivalent pair `mcx-cascade-seed29-width8-equiv`: 0.852 ms alone, 1.05 ms with the pre-pass.
- `zdd-native`: the pre-pass refuted 23 of 24 different pairs on every trial (11 of 12 rare-difference mutants); 3 pairs the engine alone could not decide within budget were rescued.
  - stop rule: do not adopt (fails: different-pair median, equivalent-pair median, equivalent-pair worst case); worst equivalent pair `mcx-cascade-seed37-width16-equiv`: 0.15 ms alone, 0.322 ms with the pre-pass.
<!-- /refutation-prepass:summary -->

## Reading the outcome

- **SAT.** The pre-pass refutes almost every different pair, ordinary and rare mutants alike,
  far faster than the solver's search. On equivalent pairs it costs a fraction of a
  millisecond. Relative to SAT calls of one to three milliseconds that fraction is too large:
  two small MCX-cascade equivalent cells exceed the 10 % worst-case bound, though the median
  equivalent overhead stays within 5 %. The rule therefore rejects adoption.
- **zdd-native.** The native engine is already sub-millisecond on most of these pairs, so the
  Python pre-pass costs more than it saves there. Its gains come where the diagram grows:
  - the Cuccaro mutants in the identity order;
  - the width-12 random-variant mutants (ratios about 0.02);
  - the three pairs the engine cannot hold within budget.
- **Misses.** The one different pair refuted on no trial is the widest rare mutant, whose
  inserted MCX has 16 controls. It then falls to the complete engine, as designed: SAT decides
  it, while `zdd-native` cannot hold that pair within its node budget with or without the
  pre-pass.

## Follow-up, not decided here

A size-gated pre-pass, for example skipped below a gate or width threshold, or with lanes scaled
to the circuit, would be a **new hypothesis**. It would need its own threshold declared before
measurement and a confirmatory run on the frozen holdout of `benchmarks/perf_families_manifest.json`.
Choosing a threshold from the cells above and re-reading this page would be fitting to
development data. The bounded escalation lot P1 is the natural place for such a policy.

## Tables

Medians in milliseconds over decisive trials. `refuted` counts the trials answered by the
pre-pass. `censored` counts trials with no decision, for the engine alone and with the
pre-pass. The tables are regenerated from the record by `benchmarks.refutation_prepass.report`.

<!-- refutation-prepass:tables -->
| pair | engine | alone ms | pre-pass ms | ratio | refuted | censored (alone/pre) |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| `gf2n-impl-n3-equiv` | sat | 1.48 | 1.4 | 0.946 | 0/15 | 0/0 |
| `gf2n-impl-n3-equiv` | zdd-native | 0.132 | 0.221 | 1.676 | 0/15 | 0/0 |
| `gf2n-impl-n3-mutant` | sat | 0.914 | 0.146 | 0.160 | 15/15 | 0/0 |
| `gf2n-impl-n3-mutant` | zdd-native | 0.131 | 0.188 | 1.436 | 15/15 | 0/0 |
| `gf2n-impl-n3-rare` | sat | 0.822 | 0.165 | 0.201 | 15/15 | 0/0 |
| `gf2n-impl-n3-rare` | zdd-native | 0.186 | 0.168 | 0.901 | 15/15 | 0/0 |
| `gf2n-impl-n4-equiv` | sat | 7.94 | 8.14 | 1.026 | 0/15 | 0/0 |
| `gf2n-impl-n4-equiv` | zdd-native | 0.13 | 0.252 | 1.934 | 0/15 | 0/0 |
| `gf2n-impl-n4-mutant` | sat | 1.24 | 0.209 | 0.169 | 15/15 | 0/0 |
| `gf2n-impl-n4-mutant` | zdd-native | 0.207 | 0.194 | 0.938 | 15/15 | 0/0 |
| `gf2n-impl-n4-rare` | sat | 2.46 | 0.217 | 0.088 | 15/15 | 0/0 |
| `gf2n-impl-n4-rare` | zdd-native | 0.215 | 0.214 | 0.996 | 15/15 | 0/0 |
| `gf2n-impl-n6-equiv` | sat | 646 | 657 | 1.017 | 0/15 | 0/0 |
| `gf2n-impl-n6-equiv` | zdd-native | 0.226 | 0.391 | 1.728 | 0/15 | 0/0 |
| `gf2n-impl-n6-mutant` | sat | 2.71 | 0.343 | 0.126 | 15/15 | 0/0 |
| `gf2n-impl-n6-mutant` | zdd-native | 0.342 | 0.372 | 1.087 | 15/15 | 0/0 |
| `gf2n-impl-n6-rare` | sat | 343 | 0.43 | 0.001 | 15/15 | 0/0 |
| `gf2n-impl-n6-rare` | zdd-native | 0.384 | 0.363 | 0.945 | 15/15 | 0/0 |
| `cuccaro-variant-n4-seed15-equiv` | sat | 2.84 | 2.96 | 1.044 | 0/15 | 0/0 |
| `cuccaro-variant-n4-seed15-equiv` | zdd-native | 0.19 | 0.331 | 1.739 | 0/15 | 0/0 |
| `cuccaro-variant-n4-seed15-mutant` | sat | 2.82 | 0.234 | 0.083 | 15/15 | 0/0 |
| `cuccaro-variant-n4-seed15-mutant` | zdd-native | 0.313 | 0.217 | 0.694 | 15/15 | 0/0 |
| `cuccaro-variant-n4-seed15-rare` | sat | 3.09 | 0.206 | 0.067 | 15/15 | 0/0 |
| `cuccaro-variant-n4-seed15-rare` | zdd-native | 0.312 | 0.23 | 0.737 | 15/15 | 0/0 |
| `cuccaro-variant-n8-seed19-equiv` | sat | 20 | 19.7 | 0.984 | 0/15 | 0/0 |
| `cuccaro-variant-n8-seed19-equiv` | zdd-native | 7.3 | 7.51 | 1.028 | 0/15 | 0/0 |
| `cuccaro-variant-n8-seed19-mutant` | sat | 1.44 | 0.459 | 0.319 | 15/15 | 0/0 |
| `cuccaro-variant-n8-seed19-mutant` | zdd-native | 7.45 | 0.395 | 0.053 | 15/15 | 0/0 |
| `cuccaro-variant-n8-seed19-rare` | sat | 8.17 | 0.43 | 0.053 | 15/15 | 0/0 |
| `cuccaro-variant-n8-seed19-rare` | zdd-native | 32.2 | 0.43 | 0.013 | 15/15 | 0/0 |
| `cuccaro-variant-n12-seed23-equiv` | sat | 18 | 18.2 | 1.015 | 0/15 | 0/0 |
| `cuccaro-variant-n12-seed23-equiv` | zdd-native | 3.27e+03 | 3.3e+03 | 1.011 | 0/15 | 0/0 |
| `cuccaro-variant-n12-seed23-mutant` | sat | 2.34 | 0.558 | 0.239 | 15/15 | 0/0 |
| `cuccaro-variant-n12-seed23-mutant` | zdd-native | 3.76e+03 | 0.548 | 0.000 | 15/15 | 0/0 |
| `cuccaro-variant-n12-seed23-rare` | sat | 19.7 | 0.628 | 0.032 | 15/15 | 0/0 |
| `cuccaro-variant-n12-seed23-rare` | zdd-native | 3.77e+03 | 0.555 | 0.000 | 15/15 | 0/0 |
| `mcx-cascade-seed29-width8-equiv` | sat | 0.852 | 1.05 | 1.236 | 0/15 | 0/0 |
| `mcx-cascade-seed29-width8-equiv` | zdd-native | 0.104 | 0.182 | 1.757 | 0/15 | 0/0 |
| `mcx-cascade-seed29-width8-mutant` | sat | 0.814 | 0.145 | 0.177 | 15/15 | 0/0 |
| `mcx-cascade-seed29-width8-mutant` | zdd-native | 0.149 | 0.107 | 0.715 | 15/15 | 0/0 |
| `mcx-cascade-seed29-width8-rare` | sat | 0.981 | 0.127 | 0.129 | 15/15 | 0/0 |
| `mcx-cascade-seed29-width8-rare` | zdd-native | 0.183 | 0.166 | 0.908 | 15/15 | 0/0 |
| `mcx-cascade-seed37-width16-equiv` | sat | 1.97 | 1.96 | 0.995 | 0/15 | 0/0 |
| `mcx-cascade-seed37-width16-equiv` | zdd-native | 0.15 | 0.322 | 2.143 | 0/15 | 0/0 |
| `mcx-cascade-seed37-width16-mutant` | sat | 0.935 | 0.243 | 0.260 | 15/15 | 0/0 |
| `mcx-cascade-seed37-width16-mutant` | zdd-native | 0.227 | 0.257 | 1.132 | 15/15 | 0/0 |
| `mcx-cascade-seed37-width16-rare` | sat | 1.17 | 0.244 | 0.208 | 15/15 | 0/0 |
| `mcx-cascade-seed37-width16-rare` | zdd-native | 0.241 | 0.31 | 1.287 | 15/15 | 0/0 |
| `mcx-cascade-seed45-width24-equiv` | sat | 2.47 | 2.72 | 1.103 | 0/15 | 0/0 |
| `mcx-cascade-seed45-width24-equiv` | zdd-native | 0.239 | 0.451 | 1.891 | 0/15 | 0/0 |
| `mcx-cascade-seed45-width24-mutant` | sat | 1.28 | 0.344 | 0.269 | 15/15 | 0/0 |
| `mcx-cascade-seed45-width24-mutant` | zdd-native | 0.313 | 0.336 | 1.071 | 15/15 | 0/0 |
| `mcx-cascade-seed45-width24-rare` | sat | 2.16 | 0.379 | 0.176 | 15/15 | 0/0 |
| `mcx-cascade-seed45-width24-rare` | zdd-native | 0.36 | 0.37 | 1.029 | 15/15 | 0/0 |
| `random-variant-gates60-seed31-width12-equiv` | sat | 47.2 | 48.3 | 1.022 | 0/15 | 0/0 |
| `random-variant-gates60-seed31-width12-equiv` | zdd-native | 22.6 | 23 | 1.022 | 0/15 | 0/0 |
| `random-variant-gates60-seed31-width12-mutant` | sat | 2.06 | 0.465 | 0.226 | 15/15 | 0/0 |
| `random-variant-gates60-seed31-width12-mutant` | zdd-native | 22.5 | 0.454 | 0.020 | 15/15 | 0/0 |
| `random-variant-gates60-seed31-width12-rare` | sat | 10.9 | 0.485 | 0.044 | 15/15 | 0/0 |
| `random-variant-gates60-seed31-width12-rare` | zdd-native | 27.5 | 0.478 | 0.017 | 15/15 | 0/0 |
| `random-variant-gates120-seed32-width20-equiv` | sat | 490 | 480 | 0.979 | 0/15 | 0/0 |
| `random-variant-gates120-seed32-width20-equiv` | zdd-native | — | — | — | 0/15 | 15/15 |
| `random-variant-gates120-seed32-width20-mutant` | sat | 7.95 | 0.8 | 0.101 | 15/15 | 0/0 |
| `random-variant-gates120-seed32-width20-mutant` | zdd-native | — | 0.775 | rescued | 15/15 | 15/0 |
| `random-variant-gates120-seed32-width20-rare` | sat | 137 | 0.848 | 0.006 | 15/15 | 0/0 |
| `random-variant-gates120-seed32-width20-rare` | zdd-native | — | 0.797 | rescued | 15/15 | 15/0 |
| `random-variant-gates200-seed33-width32-equiv` | sat | 297 | 294 | 0.989 | 0/15 | 0/0 |
| `random-variant-gates200-seed33-width32-equiv` | zdd-native | — | — | — | 0/15 | 15/15 |
| `random-variant-gates200-seed33-width32-mutant` | sat | 11.7 | 1.26 | 0.108 | 15/15 | 0/0 |
| `random-variant-gates200-seed33-width32-mutant` | zdd-native | — | 1.23 | rescued | 15/15 | 15/0 |
| `random-variant-gates200-seed33-width32-rare` | sat | 232 | 224 | 0.967 | 0/15 | 0/0 |
| `random-variant-gates200-seed33-width32-rare` | zdd-native | — | — | — | 0/15 | 15/15 |

| engine | different: median ratio (n) | equivalent: median / worst ratio (n) | rescued | stop rule |
| --- | ---: | ---: | ---: | --- |
| sat | 0.145 (24) | 1.016 / 1.236 (12) | 0 | do not adopt |
| zdd-native | 0.904 (20) | 1.733 / 2.143 (10) | 3 | do not adopt |
<!-- /refutation-prepass:tables -->

## Limitations

- **Setting.** One machine, one interpreter, development pairs only; the holdout was not run.
- **Contract.** Full-observation contracts only. The pre-pass also handles constants,
  assumptions, partial and mapped observation and restored wires; those paths are covered by
  `tests/test_bit_parallel.py`, not measured here.
- **Scale.** Sub-millisecond medians are dominated by call overhead. The tables report medians
  only; the per-trial times are in the record.
- **Memory.** The recorded run kept no memory figure. Later runs of the harness record the
  process peak RSS.
- **Variable order.** `zdd-native` ran in the default identity order, so the native gains on the
  Cuccaro mutants measure that order's explosion, not the engine at its best order.
- **No change.** No default or public API changes: the module stays in `symq.labs`, opt-in.
