# Watched-literal DRUP-to-LRAT elaboration: paired run and stop rule — 2026-11-30

Lot C1 of the [performance roadmap](https://github.com/yoch/symq/pull/302). This page records
the elaboration methods of `symq.labs.lrat_export` ([note](../labs/lrat-elaboration.md)) on
fixed Glucose traces and reads the stop rule the roadmap declared before any measurement.
**The rule is met.**

The elaborator is an untrusted producer. Every trace it emitted was checked by the unchanged
`symq.labs.lrat_rup` kernel, so these timings concern proof production. They do not concern
what a proof establishes.

## Record and protocol

- **Record:** [`data/2026-11-30-lrat-elaboration/lrat-elaboration.json`](data/2026-11-30-lrat-elaboration/lrat-elaboration.json),
  with its SHA-256 in [`data/2026-11-30-lrat-elaboration/SHA256SUMS`](data/2026-11-30-lrat-elaboration/SHA256SUMS).
- **Measured tree:** commit `6fd1ba11b626f7530760f2e79332d076a506d9fb`, clean, native core ABI 6,
  python-sat 1.9.dev25, CPython 3.13.18. The record also pins the SHA-256 of `lrat_export.py`,
  `lrat_rup.py` and the harness, as they were at that commit. The harness gained its reporting
  functions (`table`, `evidence`, `--report`) and later fixes after the run. Those changes only
  read records, so its current hash differs from the recorded `harness_sha256`. It ran on the machine of the
  [stage profile](https://github.com/yoch/symq/pull/303) (4 CPUs, idle).
- **Run:** 2026-11-30 from 00:06 to 00:34 UTC, right after the S2 run, with no other process
  running.
- **Command:** `python -m benchmarks.lrat_elaboration --repetitions 15 --output lrat-elaboration.json`.
- **Formulas:** eleven UNSAT formulas, all development material:
  - miters of Cuccaro adders of 4–16 bits against sound-rewrite variants;
  - miters of seeded random X/MCX circuits of width 6–12 against such variants;
  - pigeonhole formulas with 4–6 holes.
- **Traces:** each formula is solved **once** by Glucose 4 with DRUP logging. The same raw trace
  is then elaborated by every method, so method timings are paired on identical input.
- **Methods:**
  - `scan`: the previous elaborator, byte for byte;
  - `watched_untrimmed`: two watched literals, deletions applied to the search database, no
    trimming;
  - `watched`: the same, then trimmed, which is the default.
- **Repetitions:** 15. In each, the (formula, method) order is shuffled with seed `20261129`,
  in a warm process.
- **Limits:** a method that exceeded its limits would have been recorded as inconclusive and
  dropped for that formula. None did.
- **Ratios:** per formula, the paired ratio is `watched` elaboration seconds over `scan`
  elaboration seconds, in the same repetition, then the median over repetitions.

The predeclared stop rule: at least a 2x median reduction of elaboration time on the miter
proof cases, with every trace accepted by the kernel. Here, a median `watched`/`scan` ratio
≤ 0.5 over the miter formulas.

## Outcome

The block and the table below are regenerated from the record by
`benchmarks.lrat_elaboration.evidence` and `table`.

<!-- lrat-elaboration:summary -->
- 495 trials over 11 formulas and 3 methods; trial statuses: ok; kernel verdicts: verified_unsat; every method emitted the same trace on every repetition: yes.
- miter cases (8): median watched/scan elaboration ratio 0.0378, worst case 0.0737, best 0.0089; trimmed trace length 0.58–0.98 of scan's.
- pigeonhole cases (3): median watched/scan elaboration ratio 0.1729, worst case 0.3841, best 0.0779; trimmed trace length 0.96–0.98 of scan's.
- stop rule (median ratio ≤ 0.5 on the miter cases, every trace accepted by the kernel): met.
<!-- /lrat-elaboration:summary -->

## Reading the outcome

- **Where the gain comes from.** Watched-literal propagation does most of the work: untrimmed
  and trimmed elaboration take nearly the same time. Trimming shortens the trace, by up to
  42 % on `adder16`, so the kernel's own check of the trimmed trace is faster too.
- **Scaling.** The gain grows with the trace, since the previous elaborator rescans a database
  that never shrinks. On the largest adder miter, elaboration went from about 75 s to about
  0.66 s.
- **Remaining cost.** The new elaborator is still slower than the kernel check on the same
  trace. A core-first, backward elaboration, which elaborates only the lemmas the final empty
  clause needs, is the natural next step; it is not done here.
- **Trust.** Nothing here changes the trust boundary. `lrat_rup` is byte for byte unchanged,
  and a defect in the producer can only lose a proof, never create one.
- **Later kernel change (note of 2026-12-15).** "Unchanged" refers to the measured commit
  `6fd1ba1`. Since then, [#313](https://github.com/yoch/symq/pull/313) changed `lrat_rup.Meter`:
  `tick` now reads the clock once every 256 visits, and every producer reads it once its result
  is built. `elaborate_drup_report` now does too. Both arms share the meter, and the run was not
  repeated after that change.

## Table

Medians in milliseconds over 15 repetitions. `LRAT steps` counts the steps each method emits:
`scan` and `watched_untrimmed` emit one per DRUP addition, `watched` emits only the reachable
ones.

<!-- lrat-elaboration:table -->
| case | CNF vars/clauses | DRUP additions/deletions | scan ms | watched untrimmed ms | watched ms | watched/scan ratio, median (min–max) | LRAT steps scan → watched | kernel check ms scan → watched |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `php4` | 20/45 | 30/9 | 4.04 | 1.61 | 1.56 | 0.3841 (0.3203–0.4746) | 30 → 29 | 1.08 → 0.863 |
| `php5` | 30/81 | 157/104 | 62.1 | 10.8 | 10.8 | 0.1729 (0.0937–0.2735) | 157 → 151 | 6.8 → 4.66 |
| `php6` | 42/133 | 888/476 | 1.81e+03 | 133 | 136 | 0.0779 (0.0613–0.0924) | 888 → 874 | 51.2 → 37.7 |
| `adder4` | 81/270 | 139/30 | 119 | 8.69 | 8.41 | 0.0737 (0.0637–0.1128) | 139 → 116 | 5.5 → 3.64 |
| `adder8` | 159/536 | 499/206 | 1.28e+03 | 43.5 | 44.1 | 0.0347 (0.0282–0.0537) | 499 → 436 | 26.1 → 15.7 |
| `adder12` | 234/797 | 1777/322 | 1.2e+04 | 186 | 184 | 0.0154 (0.0137–0.0191) | 1777 → 1413 | 101 → 46 |
| `adder16` | 351/1203 | 3891/1035 | 7.47e+04 | 672 | 664 | 0.0089 (0.0074–0.0111) | 3891 → 2252 | 364 → 81.6 |
| `random_mcx6` | 120/401 | 488/274 | 1.22e+03 | 81.1 | 82.8 | 0.0666 (0.0549–0.0863) | 488 → 475 | 55.4 → 28.3 |
| `random_mcx8` | 155/515 | 950/401 | 4.55e+03 | 189 | 187 | 0.0408 (0.0382–0.0551) | 950 → 927 | 121 → 53.9 |
| `random_mcx10` | 141/466 | 857/49 | 3.39e+03 | 134 | 139 | 0.0424 (0.0347–0.0557) | 857 → 795 | 89.9 → 44.7 |
| `random_mcx12` | 215/725 | 983/5 | 5.78e+03 | 134 | 135 | 0.0233 (0.0213–0.0327) | 983 → 895 | 101 → 41 |
<!-- /lrat-elaboration:table -->

## Limitations

- **Scope.** One machine and interpreter; development formulas only; no holdout.
- **Traces.** Each formula was solved once, so the traces are Glucose's on this machine. Another
  solver or build can produce other traces.
- **Lean.** Lean itself was not run. The trimmed traces keep the contiguous clause ids that
  `symq.labs.lrat_lean` requires, which the tests check.
- **Memory.** The record's RSS figures are cumulative process peaks, not per-trial memory.
- **Default.** The new elaborator is the default producer in `prove_cnf` on this branch, and
  `method="scan"` stays available. Merging that default is the maintainer's decision.
