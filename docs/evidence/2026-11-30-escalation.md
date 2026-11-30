# Bounded exact escalation: development and confirmatory holdout runs — 2026-11-30

Lot P1 of the [performance roadmap](https://github.com/yoch/symq/pull/302).
`symq.labs.escalation.verify_escalating` ([note](../labs/escalation.md)) tries cheap exact
engines first, in a fixed order:
1. the bit-parallel pre-pass;
2. `linear`;
3. `zdd-native` with `order="auto"`, under bounds;
4. SAT.

Its parameters were frozen in the roadmap's protocol amendment before any P1 measurement. This
page records two runs:
- the informative run on the development pairs;
- the **single** confirmatory run on the frozen holdout, on which the decision rests.

**The rule is not met on the holdout.** P1's maximum regret, 2.619, is far below every
baseline's. But its median regret, 1.392, is above that of `zdd-native` with `order="auto"`,
1.314. P1 stays an opt-in research module and is not recommended.

## Record and protocol

- **Records:** in [`data/2026-11-30-escalation/`](data/2026-11-30-escalation/), with their
  SHA-256 in [`SHA256SUMS`](data/2026-11-30-escalation/SHA256SUMS):
  - `escalation-development.json`;
  - `escalation-holdout.json`.
- **Measured tree:**
  - commit `653189c54a36b88228954e3d9ce9e7e3b87bdc68`, clean, for both runs;
  - native core ABI 6, python-sat 1.9.dev25, CPython 3.13.18.

  That commit, the policy commit, was made at 02:45 UTC, after the amendment and before either
  run.
- **Machine:** the one used for the [stage profile](2026-11-29-stage-profile.md), an Intel Xeon
  at 2.10 GHz with 4 CPUs and 16 GiB.
- **Runs,** 2026-11-30, at the end of a serial series of measurements, with no other
  measurement or test running:
  - development: 05:07:21 to 05:21:29 UTC;
  - holdout: 05:23:02 to 05:41:30 UTC, started once the development run had ended without error.
- **Commands:**
  - `python -m benchmarks.escalation --output escalation-development.json`;
  - `python -m benchmarks.escalation --partition holdout --allow-holdout --output escalation-holdout.json`.
- **Pairs:**
  - development: the 36 development pairs of `benchmarks/perf_families_manifest.json`, 12
    equivalent and 24 different;
  - holdout: its 27 holdout pairs, 9 equivalent and 18 different, timed here for the first and
    only time for P1. They come from the same four families: 9 Cuccaro variants and 6 each of
    the `gf2n-impl`, `mcx-cascade` and `random-variant` pairs.
- **Strategies,** each under a 5 s budget per pair:
  - `p1`: `verify_escalating` with the frozen policy;
  - `p1_aa`: the same call again, as the A/A arm;
  - `sat`: `check_sat_equivalence` alone;
  - `zdd_identity`: `check_equivalence(backend="zdd-native")` in the default identity order;
  - `zdd_auto`: the same with `order="auto"`.

  The two ZDD baselines also get a 4,000,000-node budget, as in the M0 profile.
- **Repetitions:** one untimed warm-up per (pair, strategy), then 15 repetitions. Each one
  shuffles every (pair, strategy) trial with seed `2026113002`.
- **Verdicts:** every decided verdict matched the frozen label; a mismatch would have aborted
  the run.
- **Memory:** the address space is capped at 6 GiB. The record keeps only the process peak RSS:
  832 MiB in development and 833 MiB in the holdout run.

The rule is the amendment's, as `benchmarks.escalation.decision` implements it:
- The regret of a strategy on a pair is its median time over the best median among `p1`,
  `sat`, `zdd_identity` and `zdd_auto`. A censored trial counts as the 5 s budget.
- P1 is adopted as a recommended opt-in only if both hold:
  - its maximum regret is strictly below each baseline's;
  - its median regret is no higher than any baseline's.

## Outcome on the holdout (decision)

The blocks below are `benchmarks.escalation.report` of each record. `tests/test_escalation.py`
regenerates them and checks the records' checksums. The time of a strategy is its median over
15 trials; `(k censored)` means that k trials did not decide.

<!-- escalation:holdout -->
Partition `holdout`; A/A ratio p1_aa/p1 per pair 0.672–1.246.

| strategy | max regret | median regret |
| --- | ---: | ---: |
| p1 | 2.619 | 1.392 |
| p1_aa | 2.684 | 1.353 |
| sat | 11117.493 | 10.423 |
| zdd_identity | 6979.380 | 3.127 |
| zdd_auto | 6979.380 | 1.314 |

Rule (P1 max regret strictly below every baseline's, median no higher): not met.

| pair | p1 ms | p1_aa ms | sat ms | zdd_identity ms | zdd_auto ms | P1 stage |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `cuccaro-variant-n10-seed121-equiv` | 0.855 | 1.06 | 30.4 | 46.6 | 0.582 | zdd |
| `cuccaro-variant-n10-seed121-mutant` | 0.596 | 0.595 | 3.75 | 48.2 | 0.783 | prepass |
| `cuccaro-variant-n10-seed121-rare` | 1.31 | 1.24 | 19.5 | 223 | 0.927 | zdd |
| `cuccaro-variant-n14-seed125-equiv` | 1.33 | 1.31 | 28.8 | 4.35e+03 | 0.857 | zdd |
| `cuccaro-variant-n14-seed125-mutant` | 0.801 | 0.788 | 9.6 | 5.03e+03 (14 censored) | 1.24 | prepass |
| `cuccaro-variant-n14-seed125-rare` | 1.76 | 1.78 | 22.4 | 5.03e+03 (15 censored) | 1.31 | zdd |
| `cuccaro-variant-n6-seed117-equiv` | 0.599 | 0.661 | 11.3 | 1.02 | 0.442 | zdd |
| `cuccaro-variant-n6-seed117-mutant` | 0.386 | 0.397 | 1.74 | 1.21 | 0.486 | prepass |
| `cuccaro-variant-n6-seed117-rare` | 0.439 | 0.378 | 2.2 | 1.66 | 0.539 | prepass |
| `gf2n-impl-n5-equiv` | 0.312 | 0.345 | 72.8 | 0.171 | 0.302 | zdd |
| `gf2n-impl-n5-mutant` | 0.408 | 0.474 | 12.4 | 0.294 | 0.35 | zdd |
| `gf2n-impl-n5-rare` | 0.774 | 0.74 | 7.45 | 0.715 | 0.729 | zdd |
| `gf2n-impl-n7-equiv` | 0.844 | 0.865 | 3.58e+03 | 0.322 | 0.484 | zdd |
| `gf2n-impl-n7-mutant` | 0.647 | 0.604 | 3.58 | 0.578 | 0.747 | prepass |
| `gf2n-impl-n7-rare` | 0.572 | 0.635 | 424 | 0.611 | 0.716 | prepass |
| `mcx-cascade-seed133-width12-equiv` | 0.204 | 0.235 | 1.16 | 0.105 | 0.234 | zdd |
| `mcx-cascade-seed133-width12-mutant` | 0.37 | 0.249 | 0.985 | 0.225 | 0.224 | zdd |
| `mcx-cascade-seed133-width12-rare` | 0.301 | 0.376 | 1.5 | 0.194 | 0.284 | zdd |
| `mcx-cascade-seed141-width20-equiv` | 0.406 | 0.413 | 1.93 | 0.168 | 0.307 | zdd |
| `mcx-cascade-seed141-width20-mutant` | 0.397 | 0.44 | 1.38 | 0.285 | 0.371 | zdd |
| `mcx-cascade-seed141-width20-rare` | 0.494 | 0.408 | 1.46 | 0.32 | 0.445 | zdd |
| `random-variant-gates150-seed132-width24-equiv` | 767 | 759 | 507 | 5e+03 (15 censored) | 5e+03 (15 censored) | sat |
| `random-variant-gates150-seed132-width24-mutant` | 1.1 | 1.16 | 11 | 5e+03 (15 censored) | 5e+03 (15 censored) | prepass |
| `random-variant-gates150-seed132-width24-rare` | 420 | 416 | 163 | 5e+03 (15 censored) | 5e+03 (15 censored) | sat |
| `random-variant-gates90-seed131-width16-equiv` | 484 | 488 | 227 | 5e+03 (15 censored) | 5e+03 (15 censored) | sat |
| `random-variant-gates90-seed131-width16-mutant` | 0.716 | 0.656 | 5.82 | 5e+03 (15 censored) | 5e+03 (15 censored) | prepass |
| `random-variant-gates90-seed131-width16-rare` | 0.72 | 0.67 | 216 | 5e+03 (15 censored) | 5e+03 (15 censored) | prepass |
<!-- /escalation:holdout -->

## Development run (information)

<!-- escalation:development -->
Partition `development`; A/A ratio p1_aa/p1 per pair 0.687–1.453.

| strategy | max regret | median regret |
| --- | ---: | ---: |
| p1 | 2.721 | 1.498 |
| p1_aa | 2.729 | 1.464 |
| sat | 2946.093 | 8.902 |
| zdd_identity | 5620.213 | 1.000 |
| zdd_auto | 5028.572 | 1.527 |

Rule (P1 max regret strictly below every baseline's, median no higher): not met.

| pair | p1 ms | p1_aa ms | sat ms | zdd_identity ms | zdd_auto ms | P1 stage |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `cuccaro-variant-n12-seed23-equiv` | 1.21 | 1.22 | 20.1 | 3.3e+03 | 0.809 | zdd |
| `cuccaro-variant-n12-seed23-mutant` | 0.714 | 0.725 | 2.29 | 3.96e+03 | 1.22 | prepass |
| `cuccaro-variant-n12-seed23-rare` | 0.703 | 0.675 | 20.6 | 3.95e+03 | 1.12 | prepass |
| `cuccaro-variant-n4-seed15-equiv` | 0.327 | 0.263 | 2.91 | 0.197 | 0.228 | zdd |
| `cuccaro-variant-n4-seed15-mutant` | 0.39 | 0.382 | 2.92 | 0.269 | 0.391 | zdd |
| `cuccaro-variant-n4-seed15-rare` | 0.382 | 0.451 | 3.08 | 0.341 | 0.38 | zdd |
| `cuccaro-variant-n8-seed19-equiv` | 0.886 | 0.819 | 20.4 | 7.56 | 0.427 | zdd |
| `cuccaro-variant-n8-seed19-mutant` | 0.492 | 0.489 | 1.58 | 7.41 | 0.578 | prepass |
| `cuccaro-variant-n8-seed19-rare` | 0.492 | 0.491 | 8.88 | 36 | 0.773 | prepass |
| `gf2n-impl-n3-equiv` | 0.178 | 0.164 | 1.57 | 0.078 | 0.147 | zdd |
| `gf2n-impl-n3-mutant` | 0.192 | 0.18 | 1.05 | 0.0961 | 0.208 | zdd |
| `gf2n-impl-n3-rare` | 0.298 | 0.296 | 0.94 | 0.166 | 0.275 | zdd |
| `gf2n-impl-n4-equiv` | 0.195 | 0.284 | 8.47 | 0.106 | 0.177 | zdd |
| `gf2n-impl-n4-mutant` | 0.307 | 0.337 | 1.51 | 0.174 | 0.242 | zdd |
| `gf2n-impl-n4-rare` | 0.291 | 0.317 | 2.46 | 0.231 | 0.268 | zdd |
| `gf2n-impl-n6-equiv` | 0.634 | 0.636 | 686 | 0.233 | 0.322 | zdd |
| `gf2n-impl-n6-mutant` | 0.48 | 0.437 | 2.91 | 0.342 | 0.521 | prepass |
| `gf2n-impl-n6-rare` | 0.483 | 0.468 | 357 | 0.335 | 0.487 | prepass |
| `mcx-cascade-seed29-width8-equiv` | 0.155 | 0.136 | 0.998 | 0.107 | 0.169 | zdd |
| `mcx-cascade-seed29-width8-mutant` | 0.283 | 0.194 | 0.726 | 0.139 | 0.166 | zdd |
| `mcx-cascade-seed29-width8-rare` | 0.274 | 0.19 | 0.961 | 0.109 | 0.168 | zdd |
| `mcx-cascade-seed37-width16-equiv` | 0.345 | 0.3 | 2.21 | 0.161 | 0.199 | zdd |
| `mcx-cascade-seed37-width16-mutant` | 0.298 | 0.337 | 1.19 | 0.169 | 0.259 | zdd |
| `mcx-cascade-seed37-width16-rare` | 0.431 | 0.36 | 1.18 | 0.193 | 0.26 | zdd |
| `mcx-cascade-seed45-width24-equiv` | 0.377 | 0.432 | 2.7 | 0.264 | 0.377 | zdd |
| `mcx-cascade-seed45-width24-mutant` | 0.509 | 0.494 | 1.46 | 0.328 | 0.438 | zdd |
| `mcx-cascade-seed45-width24-rare` | 0.583 | 0.587 | 2.16 | 0.336 | 0.458 | zdd |
| `random-variant-gates120-seed32-width20-equiv` | 758 | 767 | 505 | 5e+03 (15 censored) | 5e+03 (15 censored) | sat |
| `random-variant-gates120-seed32-width20-mutant` | 0.994 | 1.01 | 8.55 | 5e+03 (15 censored) | 5e+03 (15 censored) | prepass |
| `random-variant-gates120-seed32-width20-rare` | 1.05 | 1.02 | 153 | 5e+03 (15 censored) | 5e+03 (15 censored) | prepass |
| `random-variant-gates200-seed33-width32-equiv` | 559 | 561 | 315 | 5e+03 (15 censored) | 5e+03 (15 censored) | sat |
| `random-variant-gates200-seed33-width32-mutant` | 1.63 | 1.58 | 12.4 | 5e+03 (15 censored) | 5e+03 (15 censored) | prepass |
| `random-variant-gates200-seed33-width32-rare` | 492 | 487 | 244 | 5e+03 (15 censored) | 5e+03 (15 censored) | sat |
| `random-variant-gates60-seed31-width12-equiv` | 25 | 23.3 | 51.5 | 21.8 | 23.8 | zdd |
| `random-variant-gates60-seed31-width12-mutant` | 0.592 | 0.589 | 2.22 | 23.8 | 23.5 | prepass |
| `random-variant-gates60-seed31-width12-rare` | 0.579 | 0.612 | 11.9 | 29.3 | 28.3 | prepass |
<!-- /escalation:development -->

## Reading

- **Where the rule fails.** On the holdout:
  - the maximum regret condition holds: 2.619 for P1, against 11,117 for `sat` and 6,979 for
    both ZDD baselines;
  - the median condition holds against `sat` (10.423) and `zdd_identity` (3.127), but not
    against `zdd_auto`: 1.392 against 1.314.

  The A/A arm `p1_aa` has a median regret of 1.353, also above 1.314. The A/A arm does not
  enter this rule.
- **P1 removes the worst cases.** It decides every trial of every pair, in both runs, within the
  5 s budget. Its worst holdout pair costs 2.62x the best strategy's time on it:
  `gf2n-impl-n7-equiv`, 0.84 ms against 0.32 ms. Each baseline fails badly on some pair:
  - `zdd_identity` leaves 119 holdout trials undecided, and `zdd_auto` 90;
  - `sat` decides every trial, but takes 3.58 s on `gf2n-impl-n7-equiv`.
- **It loses the median on sub-millisecond pairs.** The best strategy takes under 1 ms on 22
  of the 27 holdout pairs.
  - On the 21 pairs where `zdd_auto` takes under 1 ms, P1 is a median 0.045 ms slower, with a
    range of −0.44 to +0.47 ms.
  - On 10 holdout pairs, all decided in under 0.72 ms, the identity order is the fastest. P1's
    ZDD stage uses `order="auto"`, as frozen.
- **A handover to SAT costs the ZDD stage's bound.** P1 decides three holdout pairs with SAT:
  the equivalent pairs of the width-16 and width-24 random variants, and the width-24 `rare`
  pair. On these it spends up to 0.25 s in the ZDD stage first: 420–767 ms against 163–507 ms
  for `sat` alone, regrets 1.51–2.57.
- **The development run fails the same median condition, against another baseline.** Its
  maximum regret is 2.721 against at least 2,946. Its median regret is 1.498, against 1.000
  for `zdd_identity`, which is the fastest strategy on 22 of the 36 development pairs.

## Consequence

The predeclared reading is negative: **P1 is not adopted as a recommended opt-in.** The module
stays a labs research module, and changes no default or public API.

The holdout's 27 pairs have now been timed for P1. A revised policy could therefore not be
confirmed on them; one example would be the identity order for small pairs, or a smaller ZDD
bound before SAT. Such a policy would need new frozen parameters and untouched pairs, that is,
a new lot. That choice belongs to the maintainer.

## Limitations

- **Coverage:** one machine, one run per partition, four synthetic families. The comparative
  cases are not part of this harness.
- **Contracts:** every pair is compared under full observation. The contract paths, which skip
  the full-observation stages, were not timed.
- **Timing:** all trials ran in one warm process. Most pairs decide in under a millisecond,
  where the median condition turns on differences of tens of microseconds.
- **Memory:** the record keeps only the process peak RSS, 832–833 MiB, most likely set by the
  ZDD baselines' explosions. P1's own memory was not measured per trial.
