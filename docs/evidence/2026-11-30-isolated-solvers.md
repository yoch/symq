# Solvers in the killable worker: paired run and stop rule — 2026-11-30

Lot S3 of the [performance roadmap](https://github.com/yoch/symq/pull/302). This page records
`symq.labs.isolated_decide` ([note](../labs/isolated-decide.md)) against the in-process SAT
miter on the eight solve-dominated cells that the roadmap's 2026-11-30 protocol amendment froze
before any S3 measurement. **The stop rule is not met.**

## Record and protocol

- **Record:** [`data/2026-11-30-isolated-solvers/isolated-solvers.json`](data/2026-11-30-isolated-solvers/isolated-solvers.json),
  with its SHA-256 in [`data/2026-11-30-isolated-solvers/SHA256SUMS`](data/2026-11-30-isolated-solvers/SHA256SUMS).
- **Measured tree:** commit `27138754d4434572b954543344ec3f55e7d0d630`, clean; python-sat
  1.9.dev25, CPython 3.13.18. The machine is the one of the
  [stage profile](2026-11-29-stage-profile.md): Intel Xeon @ 2.10 GHz, 4 CPUs.
- **Run:** 2026-11-30 from 02:59:57 to 03:06:47 UTC, the first of a serial series of
  measurements. The load average was 0.09 at the start, and no other measurement or test ran
  during it.
- **Command:** `python -m benchmarks.isolated_solvers --progress --output isolated-solvers.json`.
- **Cells:** the eight cells of the amendment. They are the SAT cells of class `search` whose
  staged median is at least 50 ms in the M0 record:
  - six development pairs of `benchmarks/perf_families_manifest.json`;
  - two classical comparative cases.

  No holdout pair was read.
- **Arms**, all with the full-output contract:
  - `inprocess_glucose` is `check_sat_equivalence`, the baseline;
  - `inprocess_glucose_aa` is the same call under another name, the A/A arm;
  - `isolated_glucose` is `decide_isolated(solver="glucose4")`;
  - `isolated_cadical` is `decide_isolated(solver="cadical195")`.

  An isolated trial pays everything a caller would pay: the CNF export, the worker start-up, the
  child's parse, the search, transport and witness replay.
- **Budgets:** 5 s per trial; 1 GiB address space for each worker, 6 GiB for the harness.
- **Repetitions:** one untimed warm-up per cell and arm, then 15 repetitions. Each repetition
  shuffles the cells and the arms of each cell, with seed `2026113003`.
- **Censoring:** a trial without a verdict enters the ratios at the 5 s budget.
- **Verdicts:** every decided verdict matched the frozen label. A mismatch would have aborted
  the run.

The rule, predeclared in the roadmap and amended before the run, has two parts:
- the median over the eight cells of the per-cell median paired ratio
  `isolated_cadical / inprocess_glucose` is at most 0.80;
- no cell is slower, where slower means a ratio above both 1.10 and the worst A/A cell ratio of
  the run.

## Outcome

The block below is `benchmarks.isolated_solvers.report` of the record.
`tests/test_isolated_solvers_bench.py` regenerates it and checks the record's checksum.

<!-- isolated-solvers:report -->
Run 2026-11-30T02:59:57+00:00 to 2026-11-30T03:06:47+00:00: 15 repetition(s), seed 2026113003, budget 5.0 s per trial, warm-up 1; Intel(R) Xeon(R) Processor @ 2.10GHz, 4 CPUs, Python 3.13.18, python-sat 1.9.dev25; SymQ 0.5.0.dev0 commit 27138754d4434572b954543344ec3f55e7d0d630 (dirty: False). Peak RSS: harness 42720 KiB, largest child 42720 KiB.

| cell | expected | inprocess_glucose ms (censored) | inprocess_glucose_aa ms (censored) | isolated_glucose ms (censored) | isolated_cadical ms (censored) |
| --- | --- | ---: | ---: | ---: | ---: |
| `gf2n-impl-n6-equiv` | equivalent | 690.0 (0/15) | 685.1 (0/15) | 758.7 (0/15) | 478.1 (0/15) |
| `gf2n-impl-n6-rare` | different | 352.7 (0/15) | 360.8 (0/15) | 109.1 (0/15) | 55.9 (0/15) |
| `random-variant-gates120-seed32-width20-equiv` | equivalent | 512.2 (0/15) | 521.8 (0/15) | 811.1 (0/15) | 258.0 (0/15) |
| `random-variant-gates120-seed32-width20-rare` | different | 145.1 (0/15) | 145.7 (0/15) | 566.5 (0/15) | 220.7 (0/15) |
| `random-variant-gates200-seed33-width32-equiv` | equivalent | 312.1 (0/15) | 309.1 (0/15) | 582.5 (0/15) | 477.5 (0/15) |
| `random-variant-gates200-seed33-width32-rare` | different | 231.2 (0/15) | 243.2 (0/15) | 467.8 (0/15) | 366.4 (0/15) |
| `kmb-gf16-original-vs-tower` | equivalent | 97.4 (0/15) | 102.8 (0/15) | 159.1 (0/15) | 160.2 (0/15) |
| `kmb-gf64-original-vs-tower` | equivalent | 3633.8 (0/15) | 3566.9 (0/15) | 3195.3 (0/15) | — (15/15) |

| cell | A/A ratio | isolated_glucose ratio | isolated_cadical ratio | slower |
| --- | ---: | ---: | ---: | --- |
| `gf2n-impl-n6-equiv` | 0.990 | 1.108 | 0.713 | no |
| `gf2n-impl-n6-rare` | 1.004 | 0.308 | 0.159 | no |
| `random-variant-gates120-seed32-width20-equiv` | 1.000 | 1.570 | 0.502 | no |
| `random-variant-gates120-seed32-width20-rare` | 0.997 | 3.784 | 1.497 | yes |
| `random-variant-gates200-seed33-width32-equiv` | 1.009 | 1.865 | 1.487 | yes |
| `random-variant-gates200-seed33-width32-rare` | 1.047 | 2.047 | 1.586 | yes |
| `kmb-gf16-original-vs-tower` | 1.021 | 1.608 | 1.610 | yes |
| `kmb-gf64-original-vs-tower` | 0.979 | 0.889 | 1.376 | yes |

Conversion overhead of the isolated arms (median ms over decided trials; `child solve` is reported by the untrusted child, `start-up and transport` is the worker wall time minus it):

| cell | arm | export | worker wall | child solve | start-up and transport | replay |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `gf2n-impl-n6-equiv` | isolated_glucose | 3.8 | 754.2 | 706.2 | 48.3 | — |
| `gf2n-impl-n6-equiv` | isolated_cadical | 4.1 | 469.5 | 419.0 | 48.1 | — |
| `gf2n-impl-n6-rare` | isolated_glucose | 4.1 | 103.4 | 50.4 | 51.4 | 0.2 |
| `gf2n-impl-n6-rare` | isolated_cadical | 4.2 | 49.8 | 0.8 | 48.9 | 0.2 |
| `random-variant-gates120-seed32-width20-equiv` | isolated_glucose | 11.3 | 796.7 | 740.4 | 52.5 | — |
| `random-variant-gates120-seed32-width20-equiv` | isolated_cadical | 10.9 | 245.2 | 187.6 | 53.9 | — |
| `random-variant-gates120-seed32-width20-rare` | isolated_glucose | 11.0 | 551.0 | 489.3 | 53.3 | 0.4 |
| `random-variant-gates120-seed32-width20-rare` | isolated_cadical | 10.9 | 200.2 | 149.9 | 52.0 | 0.5 |
| `random-variant-gates200-seed33-width32-equiv` | isolated_glucose | 18.3 | 557.8 | 497.0 | 55.6 | — |
| `random-variant-gates200-seed33-width32-equiv` | isolated_cadical | 17.5 | 448.8 | 396.1 | 54.5 | — |
| `random-variant-gates200-seed33-width32-rare` | isolated_glucose | 19.6 | 434.4 | 377.6 | 54.2 | 0.7 |
| `random-variant-gates200-seed33-width32-rare` | isolated_cadical | 18.0 | 345.1 | 291.6 | 54.9 | 0.8 |
| `kmb-gf16-original-vs-tower` | isolated_glucose | 3.7 | 153.7 | 102.1 | 50.1 | — |
| `kmb-gf16-original-vs-tower` | isolated_cadical | 3.6 | 155.8 | 102.8 | 52.1 | — |
| `kmb-gf64-original-vs-tower` | isolated_glucose | 6.0 | 3188.1 | 3140.5 | 51.5 | — |
| `kmb-gf64-original-vs-tower` | isolated_cadical | — | — | — | — | — |

Rule: median over the cells of isolated_cadical/inprocess_glucose <= 0.8, and no cell slower: ratio > max(1.1, worst A/A cell ratio). Worst A/A cell ratio 1.047, so a cell is slower above 1.100.
- `isolated_cadical`: median cell ratio 1.431 (range 0.159–1.610), slower cells: `random-variant-gates120-seed32-width20-rare`, `random-variant-gates200-seed33-width32-equiv`, `random-variant-gates200-seed33-width32-rare`, `kmb-gf16-original-vs-tower`, `kmb-gf64-original-vs-tower`.
- `isolated_glucose` (information): median cell ratio 1.589 (range 0.308–3.784).
- Reading: **rule not met**.
<!-- /isolated-solvers:report -->

## Reading

- **Rule not met.** The median ratio of `isolated_cadical` is 1.431, against the 0.80 required.
  Five of the eight cells are slower than the 1.100 bound; the worst A/A ratio is 1.047, so the
  1.10 floor applies.
- **CaDiCaL behind the worker wins on three cells and loses on five.**
  - It wins on both `gf2n-impl-n6` cells (0.713 and 0.159) and on the width-20 equivalent
    variant (0.502).
  - It loses on the other random variants and on both KMB cases.
  - On `kmb-gf64-original-vs-tower`, CaDiCaL did not decide within 5 s in any of the 15
    trials, while in-process Glucose decides it in 3.6 s.
- **Fixed cost of the isolation.** The worker's start-up and transport cost 48–56 ms per call,
  and the CNF export 4–20 ms. Witness replay is under 1 ms. On `kmb-gf16-original-vs-tower`
  (97 ms in process), that fixed cost alone is about half of the baseline.
- **`isolated_glucose` is information, not part of the rule.** It runs the same solver as the
  baseline, behind the same isolation, but on the exported CNF. Its clause order can send
  Glucose down another search: on the width-20 `rare` variant, the child's own solve takes
  489 ms against 145 ms for the whole in-process call. Its median ratio, 1.589, measures clause
  order and isolation together.

## Consequence

The roadmap's reading is **negative**: on this set, isolating a non-interruptible solver does
not pay for itself. The in-process Glucose route stays the SAT route.

`decide_isolated` remains an opt-in research module. What it offers does not depend on this
speed rule:
- a killable, resource-capped worker for a solver without `interrupt()`;
- witness replay in the parent;
- optional DRUP traces checked by `lrat_rup`.

Whether to keep it is the maintainer's decision. A new solver or set would be a new lot with
its own predeclared rule; it is not a re-reading of this run.

## Limitations

- **One machine, one run, eight cells.** The cells were selected from the M0 record as
  solve-dominated for Glucose in process, a selection that favours the baseline's own search.
- **Memory.** The record keeps the process-wide peak RSS of the harness and of its largest
  reaped child (`ru_maxrss`), not a figure per trial.
- **Not covered:**
  - the proof-producing (`proof=True`) path;
  - CaDiCaL's own budget options;
  - any solver other than Glucose 4 and CaDiCaL 1.9.5.
