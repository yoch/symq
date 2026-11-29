# Stage profile of the SAT miter and the native ZDD check — 2026-11-29

Lot M0 of the [performance roadmap](https://github.com/yoch/symq/pull/302). The other lots each
target one stage of a check: encoding, clause loading, solver search, witness replay, symbolic
simulation. This page measures which stage actually dominates, on the reference tree only. It
compares no two implementations and makes **no speedup claim**.

## Record and protocol

- **Record:** [`data/2026-11-29/stage-profile.json`](data/2026-11-29/stage-profile.json), with
  its SHA-256 in [`data/2026-11-29/SHA256SUMS`](data/2026-11-29/SHA256SUMS).
- **Measured tree:**
  - commit `759ec40442e8405e62338cd7466bda414f71bf7c`, clean;
  - native core ABI 6, python-sat 1.9.dev25, CPython 3.13.18;
  - Linux 6.18.44 on an Intel Xeon @ 2.10 GHz, 4 CPUs, 16 GiB.
- **Run:** 2026-11-29 from 23:20 to 23:40 UTC, on an otherwise idle machine. Load average was
  0.19 at the start; no other measurement or test ran during it.
- **Command:** `python -m benchmarks.stage_profile --repetitions 15 --output stage-profile.json`.
- **Pairs:**
  - the 36 *development* pairs of `benchmarks/perf_families_manifest.json`;
  - the 9 classical development cases of the comparative pilot.

  The frozen holdout was not run.
- **Repetitions:** one untimed warm-up per cell, then 15 repetitions. Each repetition runs every
  (pair, engine, staged/public) trial in an order shuffled by seed `2026112901`.
- **Budgets per trial:** 5 s deadline, 4,000,000 native nodes, a 6 GiB address-space cap.
- **Verdicts:** every decisive verdict matched the frozen label; a mismatch would have aborted
  the run.
- **Peak RSS** of the whole run: 835 MiB (process high-water mark, not per trial).

A *staged* trial runs the steps of the public call one by one and times each. A *public* trial
times the public call itself. Their ratio shows that the stages account for the call.

## Summary

The block below is regenerated from the record by `benchmarks.stage_profile.evidence`.
`tests/test_stage_profile.py` checks that it matches.

<!-- stage-profile:summary -->
- `sat`: 45 cells; dominant stage: encoding+loading 7, mixed 1, search 37; staged/public median ratio 0.980 (range 0.813–1.069).
  - validation + encoding + loading: median 0.82 ms, maximum 4.6 ms; search: 0.321 to 3.91e+03 ms.
  - equivalent pairs whose time is dominated by search: 17 of 17.
- `zdd-native`: 45 cells; dominant stage: censored 6, overhead 12, simulation 27; staged/public median ratio 0.946 (range 0.572–1.119).
  - censored on every trial (nodes limit): `random-variant-gates120-seed32-width20-equiv`, `random-variant-gates120-seed32-width20-mutant`, `random-variant-gates120-seed32-width20-rare`, `random-variant-gates200-seed33-width32-equiv`, `random-variant-gates200-seed33-width32-mutant`, `random-variant-gates200-seed33-width32-rare`.
<!-- /stage-profile:summary -->

## What this means for the lots

These are profile observations on development pairs. They decide which lots are worth measuring,
not whether any lot helps.

| Lot | What the profile shows | Consequence |
| --- | --- | --- |
| S2, encoder canonicalization | Validation, encoding and clause loading together stay within a few milliseconds on every cell. Search dominates every equivalent pair. | A smaller CNF can only save those milliseconds directly. S2 is therefore judged end to end, on its own paired run: any gain must come through the structure it gives the solver. |
| S3, other solvers in a killable worker | Search is the dominant stage. It is largest on the KMB tower pairs, the GF(2^n) decompositions and the wide random pairs. | S3 targets the dominant stage. The worker start-up the comparative pilot measured (0.1–0.2 s) can only pay off on those search-heavy cells. |
| S4, affine/XOR structure | The most search-heavy pairs relative to their size are the GF(2^n) and KMB multiplier pairs, which are XOR-rich. | S4 stays a research lot, to be tried on these pairs first. |
| R1, refutation pre-pass | Ordinary mutants are decided by SAT in a few milliseconds. The rare-difference mutants cost SAT up to hundreds of milliseconds of search. `zdd-native` runs out of nodes on the wide random pairs whatever their label. | R1 is measured on its own (lot R1). Its value lies in the rare mutants and the pairs the symbolic engine cannot hold. |
| Z1/Z2, native micro-tuning | `zdd-native` is either sub-millisecond, or limited by the size of one circuit's diagram: `simulate_right` on the Cuccaro variants, the node budget on the wide random pairs. | No constant-factor change addresses a diagram explosion. Z1/Z2 stay low priority. The variable-order policy (#48) and bounded escalation (lot P1) address the explosions. |
| C1, LRAT elaboration | Not part of this profile. | Measured by its own harness (lot C1). |

## Tables

Medians in milliseconds over the decisive staged trials, per stage. `staged` is the sum of the
stages and `public` is the median of the public call. `class` is the dominant stage:

- `search`: the solver's search is at least half of the staged time;
- `encoding+loading`: validation, encoding and loading together are at least half;
- `mixed` (SAT): neither of the two above is half;
- `simulation`: simulating the two circuits is at least half;
- `overhead` (native): manager construction and comparison together exceed simulation;
- `censored`: no trial was decisive.

The last column counts censored trials out of all trials. The tables are regenerated from the
record by `benchmarks.stage_profile.report`.

<!-- stage-profile:tables -->
### `sat` (median ms over decisive staged trials)

| pair | w | validate | encode | load | solve | model | replay | cleanup | staged | public | class | censored |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| `gf2n-impl-n3-equiv` | 9 | 0.0305 | 0.136 | 0.114 | 1.19 | 0 | 0 | 0.0116 | 1.51 | 1.66 | search | 0/30 |
| `gf2n-impl-n3-mutant` | 9 | 0.0276 | 0.129 | 0.149 | 0.619 | 0.00534 | 0.0589 | 0.00962 | 0.981 | 1.01 | search | 0/30 |
| `gf2n-impl-n3-rare` | 9 | 0.0346 | 0.145 | 0.137 | 0.497 | 0.00711 | 0.0584 | 0.0104 | 0.902 | 1.07 | search | 0/30 |
| `gf2n-impl-n4-equiv` | 12 | 0.0382 | 0.196 | 0.226 | 8.23 | 0 | 0 | 0.0236 | 8.69 | 8.8 | search | 0/30 |
| `gf2n-impl-n4-mutant` | 12 | 0.0487 | 0.19 | 0.207 | 0.923 | 0.00869 | 0.0933 | 0.0123 | 1.49 | 1.39 | search | 0/30 |
| `gf2n-impl-n4-rare` | 12 | 0.0484 | 0.202 | 0.235 | 2.05 | 0.01 | 0.0872 | 0.0156 | 2.62 | 2.69 | search | 0/30 |
| `gf2n-impl-n6-equiv` | 18 | 0.0679 | 0.413 | 0.401 | 737 | 0 | 0 | 0.0747 | 738 | 738 | search | 0/30 |
| `gf2n-impl-n6-mutant` | 18 | 0.0752 | 0.41 | 0.403 | 1.82 | 0.0145 | 0.169 | 0.0196 | 2.92 | 3.02 | search | 0/30 |
| `gf2n-impl-n6-rare` | 18 | 0.0918 | 0.437 | 0.44 | 382 | 0.0273 | 0.216 | 0.0596 | 383 | 384 | search | 0/30 |
| `cuccaro-variant-n4-seed15-equiv` | 10 | 0.0528 | 0.244 | 0.227 | 2.55 | 0 | 0 | 0.0196 | 3.16 | 3.09 | search | 0/30 |
| `cuccaro-variant-n4-seed15-mutant` | 10 | 0.0466 | 0.235 | 0.226 | 2.42 | 0.0116 | 0.0958 | 0.0158 | 3.04 | 3.13 | search | 0/30 |
| `cuccaro-variant-n4-seed15-rare` | 10 | 0.0572 | 0.227 | 0.237 | 2.57 | 0.0114 | 0.106 | 0.0163 | 3.24 | 3.24 | search | 0/30 |
| `cuccaro-variant-n8-seed19-equiv` | 18 | 0.0825 | 0.437 | 0.375 | 20.8 | 0 | 0 | 0.0365 | 21.9 | 22.3 | search | 0/30 |
| `cuccaro-variant-n8-seed19-mutant` | 18 | 0.0932 | 0.405 | 0.372 | 0.347 | 0.0179 | 0.16 | 0.0165 | 1.43 | 1.57 | encoding+loading | 0/30 |
| `cuccaro-variant-n8-seed19-rare` | 18 | 0.0871 | 0.432 | 0.392 | 7.94 | 0.0179 | 0.203 | 0.0279 | 9.29 | 9.01 | search | 0/30 |
| `cuccaro-variant-n12-seed23-equiv` | 26 | 0.114 | 0.694 | 0.616 | 19 | 0 | 0 | 0.0502 | 20.8 | 21 | search | 0/30 |
| `cuccaro-variant-n12-seed23-mutant` | 26 | 0.119 | 0.787 | 0.611 | 0.497 | 0.028 | 0.251 | 0.0258 | 2.34 | 2.43 | encoding+loading | 0/30 |
| `cuccaro-variant-n12-seed23-rare` | 26 | 0.117 | 0.805 | 0.62 | 19.8 | 0.0286 | 0.297 | 0.0443 | 21.7 | 21.9 | search | 0/30 |
| `mcx-cascade-seed29-width8-equiv` | 8 | 0.0324 | 0.14 | 0.133 | 0.703 | 0 | 0 | 0.0129 | 1.04 | 1.15 | search | 0/30 |
| `mcx-cascade-seed29-width8-mutant` | 8 | 0.0327 | 0.122 | 0.108 | 0.359 | 0.00547 | 0.0429 | 0.00922 | 0.648 | 0.796 | search | 0/30 |
| `mcx-cascade-seed29-width8-rare` | 8 | 0.0313 | 0.132 | 0.118 | 0.504 | 0.00833 | 0.0567 | 0.0093 | 0.862 | 0.926 | search | 0/30 |
| `mcx-cascade-seed37-width16-equiv` | 16 | 0.0443 | 0.279 | 0.236 | 1.54 | 0 | 0 | 0.0177 | 2.09 | 2.06 | search | 0/30 |
| `mcx-cascade-seed37-width16-mutant` | 16 | 0.0421 | 0.274 | 0.208 | 0.329 | 0.0103 | 0.0746 | 0.0115 | 0.95 | 1.12 | encoding+loading | 0/30 |
| `mcx-cascade-seed37-width16-rare` | 16 | 0.0462 | 0.293 | 0.236 | 0.438 | 0.0103 | 0.104 | 0.0148 | 1.14 | 1.29 | encoding+loading | 0/30 |
| `mcx-cascade-seed45-width24-equiv` | 24 | 0.0663 | 0.432 | 0.322 | 1.76 | 0 | 0 | 0.0198 | 2.59 | 2.6 | search | 0/30 |
| `mcx-cascade-seed45-width24-mutant` | 24 | 0.0684 | 0.458 | 0.324 | 0.382 | 0.0147 | 0.115 | 0.0163 | 1.45 | 1.44 | encoding+loading | 0/30 |
| `mcx-cascade-seed45-width24-rare` | 24 | 0.0797 | 0.458 | 0.324 | 1.27 | 0.0145 | 0.143 | 0.0193 | 2.35 | 2.54 | search | 0/30 |
| `random-variant-gates60-seed31-width12-equiv` | 12 | 0.101 | 0.734 | 0.588 | 51.8 | 0 | 0 | 0.0698 | 53.5 | 53.9 | search | 0/30 |
| `random-variant-gates60-seed31-width12-mutant` | 12 | 0.104 | 0.747 | 0.591 | 0.587 | 0.028 | 0.245 | 0.0274 | 2.37 | 2.51 | encoding+loading | 0/30 |
| `random-variant-gates60-seed31-width12-rare` | 12 | 0.0966 | 0.79 | 0.602 | 10.8 | 0.024 | 0.241 | 0.0332 | 12.7 | 13.1 | search | 0/30 |
| `random-variant-gates120-seed32-width20-equiv` | 20 | 0.192 | 1.56 | 1.12 | 547 | 0 | 0 | 0.136 | 550 | 542 | search | 0/30 |
| `random-variant-gates120-seed32-width20-mutant` | 20 | 0.186 | 1.48 | 1.05 | 5.66 | 0.0388 | 0.442 | 0.089 | 9 | 9.32 | search | 0/30 |
| `random-variant-gates120-seed32-width20-rare` | 20 | 0.175 | 1.42 | 1.06 | 153 | 0.0516 | 0.47 | 0.117 | 156 | 156 | search | 0/30 |
| `random-variant-gates200-seed33-width32-equiv` | 32 | 0.278 | 2.38 | 1.65 | 323 | 0 | 0 | 0.202 | 329 | 330 | search | 0/30 |
| `random-variant-gates200-seed33-width32-mutant` | 32 | 0.28 | 2.28 | 1.71 | 7.46 | 0.0489 | 0.712 | 0.0957 | 12.8 | 13.6 | search | 0/30 |
| `random-variant-gates200-seed33-width32-rare` | 32 | 0.288 | 2.5 | 1.82 | 248 | 0.0669 | 0.753 | 0.19 | 254 | 251 | search | 0/30 |
| `kmb-gf16-original-vs-tower` | 12 | 0.0757 | 0.378 | 0.373 | 106 | 0 | 0 | 0.0528 | 106 | 107 | search | 0/30 |
| `kmb-gf64-original-vs-tower` | 18 | 0.105 | 0.585 | 0.537 | 3.91e+03 | 0 | 0 | 0.094 | 3.91e+03 | 3.88e+03 | search | 0/30 |
| `kmb-gf16-target-flip-mutant` | 12 | 0.0698 | 0.361 | 0.352 | 0.343 | 0.0171 | 0.13 | 0.0141 | 1.29 | 1.45 | encoding+loading | 0/30 |
| `qcec-rd73-commuting-variant` | 25 | 0.0685 | 0.318 | 0.263 | 2.06 | 0 | 0 | 0.02 | 2.75 | 2.8 | search | 0/30 |
| `qcec-rd73-final-x-mutant` | 25 | 0.0624 | 0.254 | 0.176 | 0.351 | 0.0094 | 0.118 | 0.0124 | 1.02 | 1.12 | mixed | 0/30 |
| `borrowed-dirty-roundtrip` | 5 | 0.015 | 0.0393 | 0.0509 | 0.331 | 0 | 0 | 0.00915 | 0.449 | 0.549 | search | 0/30 |
| `borrowed-dirty-missing-uncompute` | 5 | 0.0155 | 0.0292 | 0.0599 | 0.321 | 0.00483 | 0.0199 | 0.00737 | 0.444 | 0.45 | search | 0/30 |
| `uncompute-nonlinear-roundtrip` | 6 | 0.0194 | 0.0426 | 0.0642 | 0.321 | 0 | 0 | 0.00806 | 0.512 | 0.495 | search | 0/30 |
| `uncompute-nonlinear-missing-gate` | 6 | 0.0176 | 0.0431 | 0.0595 | 0.403 | 0.00535 | 0.0233 | 0.00783 | 0.553 | 0.566 | search | 0/30 |

### `zdd-native` (median ms over decisive staged trials)

| pair | w | manager | simulate_left | simulate_right | compare | staged | public | class | censored |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| `gf2n-impl-n3-equiv` | 9 | 0.0299 | 0.0251 | 0.0291 | 0.00498 | 0.0855 | 0.15 | simulation | 0/30 |
| `gf2n-impl-n3-mutant` | 9 | 0.0263 | 0.0225 | 0.026 | 0.0398 | 0.119 | 0.174 | overhead | 0/30 |
| `gf2n-impl-n3-rare` | 9 | 0.043 | 0.0308 | 0.0557 | 0.0484 | 0.197 | 0.202 | overhead | 0/30 |
| `gf2n-impl-n4-equiv` | 12 | 0.0439 | 0.0396 | 0.046 | 0.00674 | 0.138 | 0.153 | simulation | 0/30 |
| `gf2n-impl-n4-mutant` | 12 | 0.0346 | 0.0364 | 0.0508 | 0.058 | 0.18 | 0.162 | overhead | 0/30 |
| `gf2n-impl-n4-rare` | 12 | 0.0341 | 0.0385 | 0.0663 | 0.0622 | 0.211 | 0.251 | overhead | 0/30 |
| `gf2n-impl-n6-equiv` | 18 | 0.0358 | 0.062 | 0.106 | 0.00605 | 0.205 | 0.249 | simulation | 0/30 |
| `gf2n-impl-n6-mutant` | 18 | 0.031 | 0.0634 | 0.106 | 0.127 | 0.332 | 0.385 | simulation | 0/30 |
| `gf2n-impl-n6-rare` | 18 | 0.0313 | 0.0668 | 0.139 | 0.138 | 0.377 | 0.384 | simulation | 0/30 |
| `cuccaro-variant-n4-seed15-equiv` | 10 | 0.0415 | 0.04 | 0.111 | 0.00617 | 0.197 | 0.255 | simulation | 0/30 |
| `cuccaro-variant-n4-seed15-mutant` | 10 | 0.0404 | 0.0436 | 0.149 | 0.0837 | 0.325 | 0.344 | simulation | 0/30 |
| `cuccaro-variant-n4-seed15-rare` | 10 | 0.0389 | 0.0461 | 0.177 | 0.101 | 0.392 | 0.35 | simulation | 0/30 |
| `cuccaro-variant-n8-seed19-equiv` | 18 | 0.044 | 0.134 | 7.59 | 0.0158 | 7.78 | 8.02 | simulation | 0/30 |
| `cuccaro-variant-n8-seed19-mutant` | 18 | 0.0455 | 0.142 | 7.93 | 0.231 | 8.36 | 8.6 | simulation | 0/30 |
| `cuccaro-variant-n8-seed19-rare` | 18 | 0.0341 | 0.133 | 34.7 | 0.332 | 35.1 | 35.3 | simulation | 0/30 |
| `cuccaro-variant-n12-seed23-equiv` | 26 | 0.0381 | 1.93 | 3.71e+03 | 0.0221 | 3.72e+03 | 3.79e+03 | simulation | 0/30 |
| `cuccaro-variant-n12-seed23-mutant` | 26 | 0.032 | 1.88 | 4.23e+03 | 2.2 | 4.23e+03 | 4.43e+03 | simulation | 0/30 |
| `cuccaro-variant-n12-seed23-rare` | 26 | 0.0396 | 1.92 | 4.37e+03 | 1.78 | 4.37e+03 | 4.35e+03 | simulation | 0/30 |
| `mcx-cascade-seed29-width8-equiv` | 8 | 0.0357 | 0.0234 | 0.0305 | 0.00579 | 0.101 | 0.128 | simulation | 0/30 |
| `mcx-cascade-seed29-width8-mutant` | 8 | 0.0274 | 0.0246 | 0.0383 | 0.0313 | 0.126 | 0.16 | overhead | 0/30 |
| `mcx-cascade-seed29-width8-rare` | 8 | 0.0248 | 0.0236 | 0.035 | 0.0392 | 0.132 | 0.152 | overhead | 0/30 |
| `mcx-cascade-seed37-width16-equiv` | 16 | 0.031 | 0.0431 | 0.0623 | 0.00495 | 0.141 | 0.184 | simulation | 0/30 |
| `mcx-cascade-seed37-width16-mutant` | 16 | 0.0409 | 0.0456 | 0.061 | 0.0658 | 0.215 | 0.239 | overhead | 0/30 |
| `mcx-cascade-seed37-width16-rare` | 16 | 0.036 | 0.0514 | 0.0751 | 0.0764 | 0.252 | 0.23 | simulation | 0/30 |
| `mcx-cascade-seed45-width24-equiv` | 24 | 0.0374 | 0.0757 | 0.111 | 0.00692 | 0.236 | 0.239 | simulation | 0/30 |
| `mcx-cascade-seed45-width24-mutant` | 24 | 0.0337 | 0.078 | 0.116 | 0.11 | 0.355 | 0.347 | simulation | 0/30 |
| `mcx-cascade-seed45-width24-rare` | 24 | 0.0371 | 0.0709 | 0.132 | 0.113 | 0.376 | 0.364 | simulation | 0/30 |
| `random-variant-gates60-seed31-width12-equiv` | 12 | 0.033 | 5.14 | 19.5 | 0.0148 | 25.1 | 23.7 | simulation | 0/30 |
| `random-variant-gates60-seed31-width12-mutant` | 12 | 0.031 | 5.16 | 17.8 | 0.768 | 24.1 | 22.9 | simulation | 0/30 |
| `random-variant-gates60-seed31-width12-rare` | 12 | 0.0363 | 5.2 | 25.4 | 0.948 | 31.9 | 30.6 | simulation | 0/30 |
| `random-variant-gates120-seed32-width20-equiv` | 20 | — | — | — | — | — | — | censored | 30/30 |
| `random-variant-gates120-seed32-width20-mutant` | 20 | — | — | — | — | — | — | censored | 30/30 |
| `random-variant-gates120-seed32-width20-rare` | 20 | — | — | — | — | — | — | censored | 30/30 |
| `random-variant-gates200-seed33-width32-equiv` | 32 | — | — | — | — | — | — | censored | 30/30 |
| `random-variant-gates200-seed33-width32-mutant` | 32 | — | — | — | — | — | — | censored | 30/30 |
| `random-variant-gates200-seed33-width32-rare` | 32 | — | — | — | — | — | — | censored | 30/30 |
| `kmb-gf16-original-vs-tower` | 12 | 0.0445 | 0.13 | 0.0345 | 0.00664 | 0.222 | 0.233 | simulation | 0/30 |
| `kmb-gf64-original-vs-tower` | 18 | 0.0201 | 0.184 | 0.0886 | 0.00625 | 0.308 | 0.352 | simulation | 0/30 |
| `kmb-gf16-target-flip-mutant` | 12 | 0.0329 | 0.117 | 0.0329 | 0.124 | 0.313 | 0.348 | overhead | 0/30 |
| `qcec-rd73-commuting-variant` | 25 | 0.0449 | 0.115 | 0.055 | 0.00759 | 0.224 | 0.218 | simulation | 0/30 |
| `qcec-rd73-final-x-mutant` | 25 | 0.0332 | 0.107 | 0.0407 | 0.107 | 0.293 | 0.34 | simulation | 0/30 |
| `borrowed-dirty-roundtrip` | 5 | 0.0371 | 0.0175 | 0.00407 | 0.00486 | 0.0644 | 0.0902 | overhead | 0/30 |
| `borrowed-dirty-missing-uncompute` | 5 | 0.0447 | 0.0197 | 0.00424 | 0.0153 | 0.0881 | 0.114 | overhead | 0/30 |
| `uncompute-nonlinear-roundtrip` | 6 | 0.0361 | 0.0141 | 0.00424 | 0.00435 | 0.0667 | 0.0957 | overhead | 0/30 |
| `uncompute-nonlinear-missing-gate` | 6 | 0.034 | 0.0176 | 0.00415 | 0.0148 | 0.0732 | 0.0805 | overhead | 0/30 |
<!-- /stage-profile:tables -->

## Limitations

- **One machine, one interpreter.** No other platform was measured. Timings below a millisecond
  are dominated by interpreter and call overhead.
- **Development material only.** The families and the comparative cases are development pairs.
  The holdout of `benchmarks/perf_families_manifest.json` is frozen for confirmatory runs of
  later lots and was not timed.
- **Coverage.** The profile measures the classical full-observation check (empty `Contract`)
  only. Partial observation, assumptions, proof export and HMR theorems are not covered.
- **Memory.** Peak RSS is a process high-water mark; there is no per-trial memory figure.
- **Variable order.** `zdd-native` runs in the default identity order. The Cuccaro variants are
  known to be order-sensitive (#48), so their native times describe that default, not the
  engine's best order.
