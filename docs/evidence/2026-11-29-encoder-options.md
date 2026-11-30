# Opt-in SAT encoder canonicalizations: paired run and stop rule — 2026-11-29

Lot S2 of the [performance roadmap](https://github.com/yoch/symq/pull/302). This page records
the eight switch combinations of `symq.labs.canonical_encoding`
([note](../labs/encoder-canonicalization.md)) against the all-off encoding (`default`). That
encoding is clause for clause the default `check_sat_equivalence` CNF. The page then reads the
stop rule the roadmap declared before any measurement. **No combination meets it.** That
negative result is the outcome of this lot; the rule is not adjusted after the fact.

## Record and protocol

- **Record:** [`data/2026-11-29-encoder-options/encoder-options.json.gz`](data/2026-11-29-encoder-options/encoder-options.json.gz),
  with its SHA-256 in
  [`data/2026-11-29-encoder-options/SHA256SUMS`](data/2026-11-29-encoder-options/SHA256SUMS).
  - The run wrote indented JSON. It was then re-serialized with sorted keys, compact
    separators and gzip (mtime 0) before being committed.
  - The harness now writes that form directly for an `--output` path ending in `.gz`.
  - The tables below are recomputed from the recorded samples, so they do not depend on key
    order.
- **Measured tree:** commit `6ee01dcd41a9ae05f2f876f01e9e22d7c6fd05fe`, clean, with native core
  ABI 6, python-sat 1.9.dev25 and CPython 3.13.18. The machine is that of the
  [stage profile](https://github.com/yoch/symq/pull/303) (4 CPUs, idle).
- **Solver:** the record does not name it. On this installation `symq.sat`'s solver factory
  selects `glucose42`. Later runs of the harness record the solver of every sample.
- **Run:** 2026-11-29 23:51 to 2026-11-30 00:06 UTC, right after the R1 run, with no other
  process running.
- **Command:** `python -m benchmarks.encoder_options --repetitions 15 --times --output encoder-options.json`.
- **Cases:** the 46 cases declared by `benchmarks/encoder_options.py`, all development material:
  - generated Cuccaro adders, MCX cascades, random MCX lists with permuted controls,
    clean-ancilla MCX ladders and GF(2^n) multipliers;
  - the supported QCEC `dev` pairs;
  - the classical comparative development cases.

  The cases declared slow (GF(2^8) multipliers and the two largest random MCX lists) were not
  run. No holdout was read.
- **Arms:** per case, nine arms: the eight combinations, plus `reference`, the unmodified
  `check_sat_equivalence`.
- **Repetitions:** 15. In each, the case order and arm order are drawn from seed `2026112902`.
- **Ratios:**
  - for each arm, per repetition, total seconds divided by those of `default` in the same
    repetition, both decided;
  - the case ratio is the median over the 15 repetitions;
  - the arm figures are taken across cases.
- **Verdicts:** every decided verdict matched the reference verdict. No trial was
  inconclusive.

The predeclared stop rule (the #210 protocol) is read per arm, across cases. Both conditions
must hold:
- the median of the case ratios is ≤ 0.80, that is, a median end-to-end gain of at least 20 %;
- no case ratio exceeds 1.10.

## Outcome

The tables below are regenerated from the record by
`benchmarks.encoder_options.decision_table` and `effects_table`. The `censored` column
counts trials where an arm was inconclusive while `default` decided; such trials count as
infinitely slower.

<!-- encoder-options:decision -->
| arm | cases | median of case ratios | min | max | cases > 1.10 | cases <= 0.80 | censored | median clauses ratio | stop rule |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| reference | 46 | 0.998 | 0.863 | 1.121 | 2 | 0 | 0 | 1.000 | does not meet |
| kary | 46 | 0.999 | 0.070 | 1.465 | 7 | 8 | 0 | 0.993 | does not meet |
| sort | 46 | 1.028 | 0.295 | 1.397 | 9 | 6 | 0 | 1.000 | does not meet |
| sort+kary | 46 | 1.011 | 0.073 | 1.523 | 6 | 8 | 0 | 0.993 | does not meet |
| fold | 46 | 0.997 | 0.426 | 1.321 | 3 | 7 | 0 | 1.000 | does not meet |
| fold+kary | 46 | 0.990 | 0.071 | 1.531 | 6 | 11 | 0 | 0.988 | does not meet |
| fold+sort | 46 | 1.021 | 0.289 | 1.352 | 7 | 10 | 0 | 1.000 | does not meet |
| fold+sort+kary | 46 | 0.975 | 0.074 | 1.473 | 5 | 11 | 0 | 0.988 | does not meet |

| arm | fastest cases (ratio, clauses ratio) | slowest cases (ratio, clauses ratio) |
| --- | --- | --- |
| kary | `mcx-random-12x60-retarget` 0.070 (0.61); `mcx-cascade-24-reversed-controls` 0.298 (0.36); `mcx-cascade-24-drop-control` 0.516 (0.64) | `qcec-dev-sym9_317-equiv` 1.465 (0.99); `adder-cuccaro-16-variant` 1.175 (0.99); `comparative-qcec-rd73-final-x-mutant` 1.149 (1.00) |
| sort | `mcx-cascade-24-reversed-controls` 0.295 (0.15); `mcx-cascade-24-drop-control` 0.470 (0.27); `mcx-cascade-12-reversed-controls` 0.534 (0.25) | `qcec-dev-sym9_317-equiv` 1.397 (1.00); `adder-cuccaro-8-variant` 1.318 (1.00); `comparative-borrowed-dirty-roundtrip` 1.252 (1.00) |
| sort+kary | `mcx-random-12x60-retarget` 0.073 (0.61); `mcx-cascade-24-reversed-controls` 0.295 (0.36); `mcx-cascade-24-drop-control` 0.531 (0.64) | `qcec-dev-sym9_317-equiv` 1.523 (0.99); `adder-cuccaro-16-variant` 1.212 (0.99); `qcec-dev-mod5adder_306-nonequiv` 1.124 (1.00) |
| fold | `mcx-ladder-32-clean` 0.426 (0.22); `mcx-ladder-16-clean` 0.580 (0.23); `mcx-ladder-32-missing-uncompute` 0.611 (0.22) | `adder-cuccaro-8-carry0` 1.321 (0.94); `comparative-uncompute-nonlinear-missing-gate` 1.138 (1.00); `mcx-cascade-12-drop-control` 1.111 (1.00) |
| fold+kary | `mcx-random-12x60-retarget` 0.071 (0.61); `mcx-cascade-24-reversed-controls` 0.291 (0.36); `mcx-ladder-32-clean` 0.494 (0.29) | `qcec-dev-sym9_317-equiv` 1.531 (0.99); `adder-cuccaro-8-carry0` 1.354 (0.94); `adder-cuccaro-16-variant` 1.181 (0.99) |
| fold+sort | `mcx-cascade-24-reversed-controls` 0.289 (0.15); `mcx-ladder-32-clean` 0.491 (0.22); `mcx-cascade-24-drop-control` 0.501 (0.27) | `adder-cuccaro-8-variant` 1.352 (1.00); `qcec-dev-sym9_317-equiv` 1.338 (1.00); `adder-cuccaro-8-carry0` 1.281 (0.94) |
| fold+sort+kary | `mcx-random-12x60-retarget` 0.074 (0.61); `mcx-cascade-24-reversed-controls` 0.301 (0.36); `mcx-ladder-32-clean` 0.526 (0.29) | `qcec-dev-sym9_317-equiv` 1.473 (0.99); `adder-cuccaro-8-carry0` 1.284 (0.94); `qcec-dev-rd84_313-nonequiv` 1.184 (1.00) |
<!-- /encoder-options:decision -->

## Reading the outcome

- **Medians.** Every option arm has a median case ratio close to 1. Most cases are left
  unchanged by most options: identical or near-identical CNF sizes, see the size table.
  Consistently with the [stage profile](https://github.com/yoch/symq/pull/303), where search
  dominates and encoding is a few milliseconds, a smaller CNF buys nothing on those cases.
- **Gains.** They are confined to the shapes each option targets. The block below summarizes
  every case an option actually shrinks, a clauses ratio below 0.9:
  - the k-ary AND on random MCX lists and wide cascades;
  - sorting on cascades with permuted controls;
  - folding constants on clean-ancilla ladders.

  The single best k-ary ratio, 0.070, is one satisfiable pair, whose time to a witness depends
  on search luck. Read the distribution, not that case.

<!-- encoder-options:targeted -->
- `kary`: 8 targeted cases, median ratio 0.615 (range 0.070–0.900; the best case is a different pair).
- `sort`: 8 targeted cases, median ratio 0.653 (range 0.295–0.987; the best case is an equivalent pair).
- `fold`: 6 targeted cases, median ratio 0.659 (range 0.426–0.764; the best case is an equivalent pair).
<!-- /encoder-options:targeted -->

- **Losses.** They occur mostly where the CNF size barely changes (clauses ratio 0.94–1.00).
  There, a different literal or clause order changes the solver's search.
- **Noise floor.** The `reference` arm emits the same CNF as `default`, yet 2 of its 46 case
  ratios exceed 1.10 (maximum 1.121). With 15 repetitions on cases of a few milliseconds, the
  no-case-above-1.10 condition is therefore close to the measurement's own noise. This is
  reported for the maintainer's attention. The rule was predeclared and is not relaxed here.

## Follow-up, not decided here

- **Targeted policy.** Applying an option only where it changes the formula, for example
  sorting only when two gates' control sets are permutations of each other, would be a new
  hypothesis. It needs a predeclared rule and a holdout run.
- **Revised protocol.** A revised worst-case condition that accounts for the measured noise
  floor, such as a bound relative to the `reference` arm or more repetitions for
  sub-10-millisecond cases, would change the protocol itself. That is the maintainer's
  decision.
- **Default encoding.** Any change to the default encoding stays a separate PR: proof CNFs are
  hashed, and `GateCNF.lean` models only binary AND/XOR.

## CNF sizes (variables/clauses, closed formula), per arm

Deterministic, computed once per case and arm. Regenerated by
`benchmarks.encoder_options.size_table`.

<!-- encoder-options:sizes -->
| case | default | kary | sort | sort+kary | fold | fold+kary | fold+sort | fold+sort+kary |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| adder-cuccaro-8-variant (equivalent) | 171/580 | 166/570 | 171/580 | 166/570 | 171/580 | 166/570 | 171/580 | 166/570 |
| adder-cuccaro-8-insert (different) | 95/296 | 95/296 | 95/296 | 95/296 | 95/296 | 95/296 | 95/296 | 95/296 |
| adder-cuccaro-8-carry0 (equivalent) | 146/493 | 144/489 | 146/493 | 144/489 | 137/461 | 137/461 | 137/461 | 137/461 |
| adder-cuccaro-16-variant (equivalent) | 361/1240 | 352/1222 | 360/1237 | 352/1222 | 361/1240 | 352/1222 | 360/1237 | 352/1222 |
| adder-cuccaro-16-insert (different) | 157/472 | 157/472 | 157/472 | 157/472 | 157/472 | 157/472 | 157/472 | 157/472 |
| adder-cuccaro-16-carry0 (equivalent) | 294/1000 | 291/994 | 294/1000 | 291/994 | 285/968 | 284/966 | 285/968 | 284/966 |
| adder-cuccaro-32-variant (equivalent) | 705/2425 | 684/2383 | 705/2425 | 684/2383 | 705/2425 | 684/2383 | 705/2425 | 684/2383 |
| adder-cuccaro-32-insert (different) | 295/881 | 295/881 | 295/881 | 295/881 | 295/881 | 295/881 | 295/881 | 295/881 |
| adder-cuccaro-32-carry0 (equivalent) | 587/2003 | 581/1991 | 587/2003 | 581/1991 | 578/1971 | 574/1963 | 578/1971 | 574/1963 |
| mcx-cascade-12-reversed-controls (equivalent) | 106/310 | 34/121 | 34/76 | 34/121 | 106/310 | 34/121 | 34/76 | 34/121 |
| mcx-cascade-12-drop-control (different) | 100/292 | 48/203 | 48/128 | 48/203 | 100/292 | 48/203 | 48/128 | 48/203 |
| mcx-cascade-24-reversed-controls (equivalent) | 364/1084 | 70/391 | 70/160 | 70/391 | 364/1084 | 70/391 | 70/160 | 70/391 |
| mcx-cascade-24-drop-control (different) | 352/1048 | 102/674 | 102/278 | 102/674 | 352/1048 | 102/674 | 102/278 | 102/674 |
| mcx-random-12x60-permuted (equivalent) | 573/1825 | 271/1194 | 502/1608 | 271/1194 | 573/1825 | 271/1194 | 502/1608 | 271/1194 |
| mcx-random-12x60-retarget (different) | 599/1902 | 259/1160 | 491/1568 | 259/1160 | 599/1902 | 259/1160 | 491/1568 | 259/1160 |
| mcx-random-14x80-permuted (equivalent) | 868/2771 | 396/1791 | 774/2487 | 396/1791 | 868/2771 | 396/1791 | 774/2487 | 396/1791 |
| mcx-random-14x80-retarget (different) | 788/2509 | 327/1467 | 624/1998 | 327/1467 | 788/2509 | 327/1467 | 624/1998 | 327/1467 |
| mcx-ladder-8-clean (equivalent) | 50/131 | 45/122 | 50/131 | 45/122 | 24/33 | 27/50 | 24/33 | 27/50 |
| mcx-ladder-8-missing-uncompute (different) | 49/127 | 44/118 | 49/127 | 44/118 | 24/33 | 27/50 | 24/33 | 27/50 |
| mcx-ladder-16-clean (equivalent) | 106/283 | 93/258 | 106/283 | 93/258 | 48/65 | 51/90 | 48/65 | 51/90 |
| mcx-ladder-16-missing-uncompute (different) | 105/279 | 92/254 | 105/279 | 92/254 | 48/65 | 51/90 | 48/65 | 51/90 |
| mcx-ladder-32-clean (equivalent) | 218/587 | 189/530 | 218/587 | 189/530 | 96/129 | 99/170 | 96/129 | 99/170 |
| mcx-ladder-32-missing-uncompute (different) | 217/583 | 188/526 | 217/583 | 188/526 | 96/129 | 99/170 | 96/129 | 99/170 |
| gf2n-4-schoolbook-vs-karatsuba (equivalent) | 117/395 | 117/395 | 117/395 | 117/395 | 117/395 | 117/395 | 117/395 | 117/395 |
| gf2n-4-flip (different) | 117/395 | 117/395 | 117/395 | 117/395 | 117/395 | 117/395 | 117/395 | 117/395 |
| gf2n-6-schoolbook-vs-karatsuba (equivalent) | 277/983 | 277/983 | 277/983 | 277/983 | 277/983 | 277/983 | 277/983 | 277/983 |
| gf2n-6-flip (different) | 277/983 | 277/983 | 277/983 | 277/983 | 277/983 | 277/983 | 277/983 | 277/983 |
| qcec-dev-c2_181-equiv (equivalent) | 426/1441 | 419/1427 | 425/1438 | 419/1427 | 426/1441 | 419/1427 | 425/1438 | 419/1427 |
| qcec-dev-c2_181-nonequiv (different) | 194/578 | 194/578 | 194/578 | 194/578 | 194/578 | 194/578 | 194/578 | 194/578 |
| qcec-dev-mod5adder_306-equiv (equivalent) | 386/1321 | 378/1305 | 386/1321 | 378/1305 | 386/1321 | 378/1305 | 386/1321 | 378/1305 |
| qcec-dev-mod5adder_306-nonequiv (different) | 173/523 | 172/521 | 173/523 | 172/521 | 173/523 | 172/521 | 173/523 | 172/521 |
| qcec-dev-rd73_312-equiv (equivalent) | 258/868 | 251/854 | 257/865 | 251/854 | 258/868 | 251/854 | 257/865 | 251/854 |
| qcec-dev-rd73_312-nonequiv (different) | 116/338 | 116/338 | 116/338 | 116/338 | 116/338 | 116/338 | 116/338 | 116/338 |
| qcec-dev-rd84_313-equiv (equivalent) | 389/1318 | 378/1296 | 389/1318 | 378/1296 | 389/1318 | 378/1296 | 389/1318 | 378/1296 |
| qcec-dev-rd84_313-nonequiv (different) | 173/515 | 173/515 | 173/515 | 173/515 | 173/515 | 173/515 | 173/515 | 173/515 |
| qcec-dev-sym9_317-equiv (equivalent) | 255/846 | 250/836 | 255/846 | 250/836 | 255/846 | 250/836 | 255/846 | 250/836 |
| qcec-dev-sym9_317-nonequiv (different) | 128/373 | 127/371 | 128/373 | 127/371 | 128/373 | 127/371 | 128/373 | 127/371 |
| comparative-kmb-gf16-original-vs-tower (equivalent) | 237/873 | 237/873 | 237/873 | 237/873 | 237/873 | 237/873 | 237/873 | 237/873 |
| comparative-kmb-gf64-original-vs-tower (equivalent) | 364/1352 | 364/1352 | 364/1352 | 364/1352 | 364/1352 | 364/1352 | 364/1352 | 364/1352 |
| comparative-kmb-gf16-target-flip-mutant (different) | 237/873 | 237/873 | 237/873 | 237/873 | 237/873 | 237/873 | 237/873 | 237/873 |
| comparative-qcec-rd73-commuting-variant (equivalent) | 169/538 | 169/538 | 169/538 | 169/538 | 169/538 | 169/538 | 169/538 | 169/538 |
| comparative-qcec-rd73-final-x-mutant (different) | 116/338 | 116/338 | 116/338 | 116/338 | 116/338 | 116/338 | 116/338 | 116/338 |
| comparative-borrowed-dirty-roundtrip (equivalent) | 10/17 | 10/17 | 10/17 | 10/17 | 10/17 | 10/17 | 10/17 | 10/17 |
| comparative-borrowed-dirty-missing-uncompute (different) | 9/13 | 9/13 | 9/13 | 9/13 | 9/13 | 9/13 | 9/13 | 9/13 |
| comparative-uncompute-nonlinear-roundtrip (equivalent) | 14/28 | 14/28 | 14/28 | 14/28 | 14/28 | 14/28 | 14/28 | 14/28 |
| comparative-uncompute-nonlinear-missing-gate (different) | 13/24 | 13/24 | 13/24 | 13/24 | 13/24 | 13/24 | 13/24 | 13/24 |
<!-- /encoder-options:sizes -->

The per-case, per-arm timing table (medians of total, encode and solve, encode share and paired
ratio) is in the record. `benchmarks.encoder_options.time_table` prints it from the record.

## Limitations

- **Scope.** One machine and interpreter; development cases only; the slow cases were not run.
- **Contracts.** Mostly full observation. Constants and restored wires appear in the carry-0
  adders and clean ladders, assumptions in no measured case.
- **Memory.** The record's memory figures are an untimed `tracemalloc` pass, which does not
  see the solver's native memory, plus the process peak RSS.
- **No change.** No default, proof path or public API changes. The module stays opt-in in
  `symq.labs`.
