# Parity-form miter encoding: paired run and stop rule — 2026-11-30

Lot S4 of the [performance roadmap](https://github.com/yoch/symq/pull/302). This page compares
`symq.labs.parity_encoding` ([note](../labs/parity-encoding.md)) with the default SAT miter on
the development cases fixed by the roadmap's 2026-11-30 protocol amendment. It reads the stop
rule that was declared before any S4 measurement. **The stop rule is not met.** Both parity
policies give large gains overall, but one sub-millisecond case is slower than the declared
bound.

## Record and protocol

- **Record:** [`data/2026-11-30-parity-encoding/parity-encoding.json`](data/2026-11-30-parity-encoding/parity-encoding.json),
  with its SHA-256 in [`data/2026-11-30-parity-encoding/SHA256SUMS`](data/2026-11-30-parity-encoding/SHA256SUMS).
- **Measured tree:** commit `cd2f7b53d5d30c96673259ca0c0fe3a295e7348d`, clean, with python-sat
  1.9.dev25 and CPython 3.13.18.
- **Machine:** the one used for the [stage profile](2026-11-29-stage-profile.md), an Intel Xeon
  at 2.10 GHz with 4 CPUs.
- **Run:** 2026-11-30, from 03:06:47 to 03:10:32 UTC. It ran right after the
  [S3 run](https://github.com/yoch/symq/pull/309), with no other measurement or test running.
- **Command:** `python -m benchmarks.parity_encoding --output parity-encoding.json`.
- **Cases:**
  - the 36 development pairs of `benchmarks/perf_families_manifest.json`;
  - the 9 classical comparative development cases.

  All use the empty contract. The harness cannot read the holdout.
- **Arms:**
  - `default`: `check_sat_equivalence`;
  - `default_aa`: the same call again, as the A/A arm;
  - `parity_whole` and `parity_nearest`: `check_parity_equivalence` with each materialization
    policy.
- **Repetitions:** one untimed warm-up per case and arm, then 15 repetitions. Each repetition
  shuffles the cases, and the arms within each case, with seed `2026113004`.
- **Budget:** 5 s per trial.
- **Verdicts:** every decided verdict matched the declared outcome; a mismatch would have
  aborted the run. No trial was undecided.

The rule is applied to each parity arm:
- the geometric mean over cases of `median(default) / median(arm)` must be at least 1.2;
- no case may be slower. A case is slower when `median(arm) / median(default)` is above both
  1.10 and the worst A/A case ratio of the same run.

## Outcome

The block below is `benchmarks.parity_encoding.report` of the record.
`tests/test_parity_encoding_bench.py` regenerates it and checks the record's checksum.

<!-- parity-encoding:report -->
Record `symq-parity-encoding-v1`: commit `cd2f7b53d5d30c96673259ca0c0fe3a295e7348d` (dirty: False), python-sat 1.9.dev25, Python 3.13.18, Intel(R) Xeon(R) Processor @ 2.10GHz, 15 repetition(s), 5.0 s per trial, seed 2026113004, 2026-11-30T03:06:47+00:00 to 2026-11-30T03:10:32+00:00.

### CNF variables / clauses

| case | expected | default | parity_whole | parity_nearest | whole AND/XOR | nearest AND/XOR |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `gf2n-impl-n3-equiv` | equivalent | 66 / 213 | 42 / 121 | 41 / 117 | 12 / 21 | 12 / 20 |
| `gf2n-impl-n3-mutant` | different | 67 / 217 | 44 / 129 | 43 / 125 | 12 / 23 | 12 / 22 |
| `gf2n-impl-n3-rare` | different | 72 / 232 | 53 / 168 | 51 / 160 | 13 / 31 | 13 / 29 |
| `gf2n-impl-n4-equiv` | equivalent | 117 / 395 | 78 / 244 | 77 / 240 | 21 / 45 | 21 / 44 |
| `gf2n-impl-n4-mutant` | different | 118 / 399 | 82 / 259 | 80 / 251 | 22 / 48 | 22 / 46 |
| `gf2n-impl-n4-rare` | different | 124 / 417 | 90 / 293 | 87 / 281 | 24 / 54 | 24 / 51 |
| `gf2n-impl-n6-equiv` | equivalent | 277 / 983 | 185 / 621 | 167 / 549 | 48 / 119 | 48 / 101 |
| `gf2n-impl-n6-mutant` | different | 277 / 983 | 185 / 621 | 168 / 553 | 48 / 119 | 48 / 102 |
| `gf2n-impl-n6-rare` | different | 286 / 1011 | 196 / 669 | 178 / 597 | 51 / 127 | 51 / 109 |
| `cuccaro-variant-n4-seed15-equiv` | equivalent | 136 / 471 | 43 / 122 | 42 / 118 | 17 / 15 | 17 / 14 |
| `cuccaro-variant-n4-seed15-mutant` | different | 136 / 471 | 49 / 149 | 45 / 133 | 17 / 22 | 17 / 18 |
| `cuccaro-variant-n4-seed15-rare` | different | 142 / 490 | 54 / 171 | 50 / 155 | 19 / 25 | 19 / 21 |
| `cuccaro-variant-n8-seed19-equiv` | equivalent | 252 / 877 | 91 / 270 | 83 / 238 | 33 / 39 | 33 / 31 |
| `cuccaro-variant-n8-seed19-mutant` | different | 251 / 873 | 88 / 261 | 82 / 237 | 33 / 37 | 33 / 31 |
| `cuccaro-variant-n8-seed19-rare` | different | 262 / 908 | 110 / 354 | 94 / 290 | 35 / 57 | 35 / 41 |
| `cuccaro-variant-n12-seed23-equiv` | equivalent | 432 / 1520 | 147 / 453 | 134 / 401 | 56 / 64 | 56 / 51 |
| `cuccaro-variant-n12-seed23-mutant` | different | 431 / 1516 | 191 / 631 | 153 / 479 | 57 / 108 | 57 / 70 |
| `cuccaro-variant-n12-seed23-rare` | different | 445 / 1560 | 152 / 486 | 137 / 426 | 57 / 69 | 57 / 54 |
| `mcx-cascade-seed29-width8-equiv` | equivalent | 62 / 195 | 20 / 55 | 20 / 55 | 8 / 3 | 8 / 3 |
| `mcx-cascade-seed29-width8-mutant` | different | 63 / 198 | 35 / 126 | 35 / 126 | 15 / 12 | 15 / 12 |
| `mcx-cascade-seed29-width8-rare` | different | 68 / 214 | 23 / 73 | 23 / 73 | 9 / 6 | 9 / 6 |
| `mcx-cascade-seed37-width16-equiv` | equivalent | 149 / 469 | 52 / 212 | 52 / 212 | 25 / 10 | 25 / 10 |
| `mcx-cascade-seed37-width16-mutant` | different | 149 / 469 | 52 / 212 | 52 / 212 | 25 / 10 | 25 / 10 |
| `mcx-cascade-seed37-width16-rare` | different | 157 / 494 | 53 / 224 | 53 / 224 | 26 / 11 | 26 / 11 |
| `mcx-cascade-seed45-width24-equiv` | equivalent | 227 / 720 | 68 / 373 | 68 / 373 | 35 / 8 | 35 / 8 |
| `mcx-cascade-seed45-width24-mutant` | different | 227 / 720 | 68 / 373 | 68 / 373 | 35 / 8 | 35 / 8 |
| `mcx-cascade-seed45-width24-rare` | different | 239 / 757 | 72 / 401 | 72 / 401 | 36 / 12 | 36 / 12 |
| `random-variant-gates60-seed31-width12-equiv` | equivalent | 409 / 1422 | 189 / 673 | 139 / 473 | 75 / 101 | 75 / 51 |
| `random-variant-gates60-seed31-width12-mutant` | different | 408 / 1418 | 172 / 608 | 137 / 468 | 75 / 85 | 75 / 50 |
| `random-variant-gates60-seed31-width12-rare` | different | 418 / 1452 | 328 / 1223 | 225 / 811 | 101 / 215 | 101 / 112 |
| `random-variant-gates120-seed32-width20-equiv` | equivalent | 736 / 2581 | 455 / 1674 | 259 / 890 | 133 / 301 | 133 / 105 |
| `random-variant-gates120-seed32-width20-mutant` | different | 737 / 2584 | 458 / 1689 | 261 / 901 | 134 / 304 | 134 / 107 |
| `random-variant-gates120-seed32-width20-rare` | different | 746 / 2612 | 545 / 2035 | 327 / 1163 | 153 / 372 | 153 / 154 |
| `random-variant-gates200-seed33-width32-equiv` | equivalent | 1225 / 4283 | 712 / 2599 | 436 / 1495 | 230 / 449 | 230 / 173 |
| `random-variant-gates200-seed33-width32-mutant` | different | 1225 / 4283 | 939 / 3486 | 619 / 2206 | 281 / 626 | 281 / 306 |
| `random-variant-gates200-seed33-width32-rare` | different | 1241 / 4332 | 724 / 2663 | 447 / 1555 | 234 / 458 | 234 / 181 |
| `kmb-gf16-original-vs-tower` | equivalent | 237 / 873 | 97 / 318 | 91 / 294 | 23 / 62 | 23 / 56 |
| `kmb-gf64-original-vs-tower` | equivalent | 364 / 1352 | 204 / 717 | 170 / 581 | 28 / 158 | 28 / 124 |
| `kmb-gf16-target-flip-mutant` | different | 237 / 873 | 97 / 318 | 91 / 294 | 23 / 62 | 23 / 56 |
| `qcec-rd73-commuting-variant` | equivalent | 169 / 538 | 159 / 510 | 110 / 314 | 24 / 109 | 24 / 60 |
| `qcec-rd73-final-x-mutant` | different | 116 / 338 | 159 / 510 | 110 / 314 | 24 / 109 | 24 / 60 |
| `borrowed-dirty-roundtrip` | equivalent | 10 / 17 | 7 / 5 | 7 / 5 | 1 / 0 | 1 / 0 |
| `borrowed-dirty-missing-uncompute` | different | 9 / 13 | 6 / 4 | 6 / 4 | 1 / 0 | 1 / 0 |
| `uncompute-nonlinear-roundtrip` | equivalent | 14 / 28 | 9 / 8 | 9 / 8 | 2 / 0 | 2 / 0 |
| `uncompute-nonlinear-missing-gate` | different | 13 / 24 | 8 / 7 | 8 / 7 | 2 / 0 | 2 / 0 |

### Median wall time (paired ratios to `default`)

| case | default ms | A/A ratio | whole ratio | nearest ratio | undecided |
| --- | ---: | ---: | ---: | ---: | ---: |
| `gf2n-impl-n3-equiv` | 1.41 | 1.037 | 0.639 | 0.673 | 0/60 |
| `gf2n-impl-n3-mutant` | 0.822 | 0.989 | 0.746 | 0.823 | 0/60 |
| `gf2n-impl-n3-rare` | 0.737 | 0.940 | 0.860 | 0.869 | 0/60 |
| `gf2n-impl-n4-equiv` | 8.52 | 1.010 | 0.479 | 0.478 | 0/60 |
| `gf2n-impl-n4-mutant` | 1.3 | 1.049 | 0.577 | 0.610 | 0/60 |
| `gf2n-impl-n4-rare` | 2.47 | 0.960 | 0.401 | 0.610 | 0/60 |
| `gf2n-impl-n6-equiv` | 733 | 1.002 | 0.181 | 0.225 | 0/60 |
| `gf2n-impl-n6-mutant` | 2.9 | 0.998 | 0.448 | 0.505 | 0/60 |
| `gf2n-impl-n6-rare` | 383 | 0.994 | 0.023 | 0.027 | 0/60 |
| `cuccaro-variant-n4-seed15-equiv` | 2.89 | 1.001 | 0.208 | 0.234 | 0/60 |
| `cuccaro-variant-n4-seed15-mutant` | 2.94 | 1.000 | 0.250 | 0.254 | 0/60 |
| `cuccaro-variant-n4-seed15-rare` | 3.12 | 0.975 | 0.243 | 0.256 | 0/60 |
| `cuccaro-variant-n8-seed19-equiv` | 21.5 | 1.000 | 0.039 | 0.043 | 0/60 |
| `cuccaro-variant-n8-seed19-mutant` | 1.4 | 0.981 | 0.702 | 0.748 | 0/60 |
| `cuccaro-variant-n8-seed19-rare` | 9.02 | 0.987 | 0.136 | 0.130 | 0/60 |
| `cuccaro-variant-n12-seed23-equiv` | 20.5 | 1.013 | 0.058 | 0.065 | 0/60 |
| `cuccaro-variant-n12-seed23-mutant` | 2.22 | 0.978 | 0.747 | 0.773 | 0/60 |
| `cuccaro-variant-n12-seed23-rare` | 21.4 | 1.010 | 0.070 | 0.075 | 0/60 |
| `mcx-cascade-seed29-width8-equiv` | 0.881 | 1.035 | 0.514 | 0.507 | 0/60 |
| `mcx-cascade-seed29-width8-mutant` | 0.583 | 0.992 | 0.909 | 1.002 | 0/60 |
| `mcx-cascade-seed29-width8-rare` | 0.723 | 1.034 | 0.699 | 0.711 | 0/60 |
| `mcx-cascade-seed37-width16-equiv` | 1.96 | 0.996 | 0.367 | 0.381 | 0/60 |
| `mcx-cascade-seed37-width16-mutant` | 0.918 | 0.952 | 0.891 | 0.891 | 0/60 |
| `mcx-cascade-seed37-width16-rare` | 1.06 | 1.011 | 0.746 | 0.769 | 0/60 |
| `mcx-cascade-seed45-width24-equiv` | 2.51 | 0.971 | 0.372 | 0.366 | 0/60 |
| `mcx-cascade-seed45-width24-mutant` | 1.26 | 0.973 | 0.837 | 0.833 | 0/60 |
| `mcx-cascade-seed45-width24-rare` | 2.2 | 0.996 | 0.557 | 0.498 | 0/60 |
| `random-variant-gates60-seed31-width12-equiv` | 53.4 | 1.008 | 0.030 | 0.029 | 0/60 |
| `random-variant-gates60-seed31-width12-mutant` | 2.24 | 0.955 | 0.745 | 0.722 | 0/60 |
| `random-variant-gates60-seed31-width12-rare` | 12.7 | 0.992 | 2.071 | 0.776 | 0/60 |
| `random-variant-gates120-seed32-width20-equiv` | 534 | 1.030 | 0.005 | 0.005 | 0/60 |
| `random-variant-gates120-seed32-width20-mutant` | 9.04 | 0.981 | 0.374 | 0.315 | 0/60 |
| `random-variant-gates120-seed32-width20-rare` | 157 | 1.008 | 0.064 | 0.031 | 0/60 |
| `random-variant-gates200-seed33-width32-equiv` | 327 | 0.989 | 0.014 | 0.012 | 0/60 |
| `random-variant-gates200-seed33-width32-mutant` | 12.6 | 0.997 | 0.525 | 0.523 | 0/60 |
| `random-variant-gates200-seed33-width32-rare` | 248 | 1.021 | 0.030 | 0.021 | 0/60 |
| `kmb-gf16-original-vs-tower` | 106 | 0.998 | 0.058 | 0.062 | 0/60 |
| `kmb-gf64-original-vs-tower` | 3.9e+03 | 0.993 | 0.033 | 0.067 | 0/60 |
| `kmb-gf16-target-flip-mutant` | 1.26 | 0.963 | 0.714 | 0.727 | 0/60 |
| `qcec-rd73-commuting-variant` | 2.56 | 0.993 | 0.392 | 0.372 | 0/60 |
| `qcec-rd73-final-x-mutant` | 0.901 | 0.992 | 1.260 | 1.200 | 0/60 |
| `borrowed-dirty-roundtrip` | 0.322 | 1.150 | 0.945 | 1.031 | 0/60 |
| `borrowed-dirty-missing-uncompute` | 0.326 | 0.917 | 0.982 | 1.023 | 0/60 |
| `uncompute-nonlinear-roundtrip` | 0.377 | 1.017 | 0.915 | 0.859 | 0/60 |
| `uncompute-nonlinear-missing-gate` | 0.315 | 1.052 | 1.097 | 1.118 | 0/60 |

Decision (complete run; 45 cases, 15 repetition(s)):

- worst A/A ratio 1.150; a case is slower above 1.150; gain threshold 1.2.
- `parity_whole`: geometric-mean gain 3.567, median ratio 0.479, max ratio 2.071, undecided trials 0; slower: `qcec-rd73-final-x-mutant`, `random-variant-gates60-seed31-width12-rare`; does not meet the rule.
- `parity_nearest`: geometric-mean gain 3.574, median ratio 0.505, max ratio 1.200, undecided trials 0; slower: `qcec-rd73-final-x-mutant`; does not meet the rule.

<!-- /parity-encoding:report -->

## Reading

- **The rule is not met, by both policies.** The geometric-mean gain is 3.567 for
  `parity_whole` and 3.574 for `parity_nearest`, against the 1.2 required. The worst-case
  condition fails:
  - the worst A/A ratio is 1.150, on `borrowed-dirty-roundtrip` (0.32 ms), so a case is slower
    above 1.150;
  - `qcec-rd73-final-x-mutant` (0.90 ms with the default) is at 1.260 with `whole` and 1.200
    with `nearest`;
  - `whole` also fails on `random-variant-gates60-seed31-width12-rare`, at 2.071.
- **Where the gains are.** The large gains are on the solve-dominated cells. Examples:
  - `random-variant` w20 `-equiv`: ratio 0.005 for both policies;
  - `gf2n-impl-n6-rare`: 0.023 (`whole`) and 0.027 (`nearest`);
  - `kmb-gf64-original-vs-tower`: 0.033 and 0.067, down from 3.9 s.

  In clauses, the `nearest` CNF is smaller than the default on all 45 cases, and the `whole`
  CNF on 44 of them.
- **Where they are not.** The case that fails the rule for both policies is
  `qcec-rd73-final-x-mutant`. The default encodes it in 116 variables and 338 clauses, `whole` in
  159/510 and `nearest` in 110/314. A larger formula can explain `whole`'s ratio, but not
  `nearest`'s: at 0.9 ms, the pure-Python encoder's fixed cost may be enough. This page does
  not establish either cause.
- **The cost is spread over the small cases.** About half of the cases decide in under 3 ms with
  the default. There, the pure-Python encoder and the solver set-up dominate, and ratios are
  close to 1, either way.

## Consequence

The predeclared reading is negative: "record as a second negative result and close the line".
The rule was not met on the development cases, so no holdout run follows, as the amendment
states. The module stays opt-in research and changes no default.

The reading rests on one case of under a millisecond, set against gains of 30–200x on the
solve-dominated cells. A narrower follow-up would need a new lot, with its own rule declared
before measuring and a holdout, for example:
- restricting the parity route to cases where it emits a smaller formula;
- applying it only above a size threshold.

That choice belongs to the maintainer. It is not a re-reading of this run.

## Limitations

- **Coverage:** one machine, one run, 45 development cases.
- **What is timed:** the whole call. The encoder is pure Python.
- **Memory:** the record keeps the peak Python allocation of an untimed encoding (`tracemalloc`)
  and the process peak RSS. The solver's native memory is not traced per trial.
- **Not measured:**
  - the archived XAG pilot's ten cases, which cannot be reproduced (see the amendment);
  - any solver with native XOR clauses: no new dependency, by decision.
