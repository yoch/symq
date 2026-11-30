# Portable LRAT proofs for the streaming Kraus SAT route: proof overhead — 2026-11-30

Lot C2 of the [performance roadmap](https://github.com/yoch/symq/pull/302).
`symq.labs.stream_proof_bundle` ([note](../labs/stream-proofs.md)) gives the SAT route of
`anchored_stream.verify_stream` a portable proof. Every solver query that the graph does not
reduce to zero becomes a closed CNF with an LRAT refutation. A solver-free consumer rebuilds
the CNF and checks the refutation with `lrat_rup`. The roadmap sets **no stop rule** for this
lot: this page reports what the proofs cost, and **makes no performance claim**.

## Record and protocol

- **Record:** [`data/2026-11-30-stream-proofs/stream-proofs.json`](data/2026-11-30-stream-proofs/stream-proofs.json),
  with its SHA-256 in [`data/2026-11-30-stream-proofs/SHA256SUMS`](data/2026-11-30-stream-proofs/SHA256SUMS).
- **Measured tree:**
  - commit `7c5755ef6c58d9ea38534a945739f0ee52f14fd5`, clean;
  - native core ABI 6, python-sat 1.9.dev25, CPython 3.13.18.

  The record also pins the SHA-256 of the harness and of the five modules on the proof path.
- **Machine:** the one used for the [stage profile](2026-11-29-stage-profile.md), an Intel Xeon
  at 2.10 GHz with 4 CPUs.
- **Run:** 2026-11-30, from 05:07:18 to 05:07:21 UTC; the timed trials took 3.0 s. It ran in a
  serial series after the Z2 run, with no other measurement or test running.
- **Command:** `python -m benchmarks.stream_proofs --output stream-proofs.json`.
- **Cases:** 46 synthetic development cases. There is no holdout for this lot.
  - the first 40 programs of the independent loader cohort: `tests/testkit/kraus_loader_cases.gen`
    with `random.Random(16400)`, the seed of `tests/test_anchored_independent.py`;
  - `benchmarks.anchored_stream.dense_case(n)` for n = 8, 16 and 32, equivalent and mutant.
- **Methods,** timed in the same warm process:
  - `verify`: `verify_stream(backend="sat")`, the baseline;
  - `export`: `export_stream_proof`. Per solver query it runs a fresh proof-logging solve,
    elaborates the trace and checks it with the kernel. Then it runs the solver-free consumer on
    its own bundle;
  - `check`: `check_stream_proof` alone, on the proved cases. It reads a bundle that one untimed
    export per case produced before the timed trials.
- **Repetitions:** 15. Each one shuffles the (case, method) order with seed `20261130`.
- **Budget:** 10 s per call.
- **Agreement:** a disagreement between `export` and `verify` would have failed the run.
- **Ratios:** each `export` and `check` trial is divided by the `verify` trial of the same case
  and repetition. The table gives the median and the range of those 15 ratios.

## Outcome

The block below is `benchmarks.stream_proofs.report` of the record.
`tests/test_stream_proof_bundle.py` regenerates it and checks the record's checksum.

<!-- stream-proofs:report -->
- 1875 trials, 15 repetition(s), 46 cases (33 proved, 13 refuted); statuses: verify equivalent, not_proved; export not_proved, proved; check proved.
- agreement of `export` with `verify_stream(backend='sat')`: yes (0 disagreement(s)); obligations the producer could not prove: 0.
- proved cases: 23 solver queries proved by LRAT, 311 decided by the graph alone; 17 of 33 needed no solver query.
- export/verify, per-case median ratio: proved cases median 2.25, min 1.87, max 6.37 (33 cases); refuted cases median 1.39, min 1.09, max 1.78 (13 cases).
- check/verify, per-case median ratio (proved cases): median 1.05, min 0.841, max 1.74 (33 cases).
- no stop rule (lot C2); a smoke run with one repetition is not a measurement.

| case | verify | export | queries: structural / proved | CNF bytes | LRAT bytes | verify ms | export ms | check ms | export/verify | check/verify |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `cohort-00` | equivalent | proved | 5: 5 / 0 | 0 | 0 | 0.429 | 0.872 | 0.442 | 2.03 (1.6–3.2) | 1.05 (0.739–1.24) |
| `cohort-01` | equivalent | proved | 7: 5 / 2 | 1013 | 184 | 1.16 | 4.54 | 1.16 | 4.35 (2.12–5.76) | 1.02 (0.556–1.44) |
| `cohort-02` | equivalent | proved | 7: 7 / 0 | 0 | 0 | 0.314 | 0.69 | 0.391 | 2.09 (1.16–2.76) | 1.13 (0.565–1.76) |
| `cohort-03` | not_proved | not_proved | 5: 4 / — | — | — | 0.666 | 0.831 | — | 1.24 (0.937–1.59) | — |
| `cohort-04` | equivalent | proved | 6: 6 / 0 | 0 | 0 | 0.317 | 0.655 | 0.327 | 2.08 (1.49–3.69) | 1 (0.56–1.46) |
| `cohort-05` | not_proved | not_proved | 4: 3 / — | — | — | 0.906 | 1.31 | — | 1.49 (1.2–1.76) | — |
| `cohort-06` | equivalent | proved | 12: 12 / 0 | 0 | 0 | 0.597 | 1.15 | 0.627 | 2 (1.73–2.34) | 1.06 (0.707–1.7) |
| `cohort-07` | equivalent | proved | 6: 6 / 0 | 0 | 0 | 0.31 | 0.621 | 0.316 | 2.03 (1.81–3.31) | 1.05 (0.859–1.61) |
| `cohort-08` | equivalent | proved | 7: 5 / 2 | 973 | 93 | 1.13 | 4.73 | 1.23 | 4.16 (3.6–4.82) | 1.13 (0.868–1.72) |
| `cohort-09` | equivalent | proved | 5: 4 / 1 | 187 | 18 | 0.604 | 1.65 | 0.515 | 2.79 (2.28–4.1) | 0.841 (0.72–0.982) |
| `cohort-10` | equivalent | proved | 5: 4 / 1 | 534 | 184 | 0.967 | 3.29 | 1.05 | 3.33 (2.97–3.93) | 1.04 (0.91–1.64) |
| `cohort-11` | equivalent | proved | 7: 6 / 1 | 405 | 139 | 0.952 | 3.17 | 0.973 | 3.17 (2.44–4.24) | 1.06 (0.832–1.74) |
| `cohort-12` | not_proved | not_proved | 6: 5 / — | — | — | 0.688 | 0.876 | — | 1.19 (0.961–1.65) | — |
| `cohort-13` | equivalent | proved | 8: 8 / 0 | 0 | 0 | 0.325 | 0.625 | 0.333 | 2.17 (1.19–3.1) | 1.14 (0.638–1.4) |
| `cohort-14` | equivalent | proved | 6: 6 / 0 | 0 | 0 | 0.358 | 0.701 | 0.375 | 2.01 (1.74–2.88) | 1.06 (0.853–1.42) |
| `cohort-15` | not_proved | not_proved | 8: 7 / — | — | — | 0.977 | 1.39 | — | 1.44 (0.877–2.26) | — |
| `cohort-16` | equivalent | proved | 5: 5 / 0 | 0 | 0 | 0.338 | 0.67 | 0.353 | 1.96 (1.47–2.44) | 1.02 (0.801–1.39) |
| `cohort-17` | equivalent | proved | 6: 6 / 0 | 0 | 0 | 0.48 | 0.986 | 0.487 | 2.09 (1.34–3.2) | 0.99 (0.615–1.81) |
| `cohort-18` | equivalent | proved | 4: 4 / 0 | 0 | 0 | 0.344 | 0.731 | 0.354 | 1.97 (1.54–3.82) | 0.992 (0.745–1.56) |
| `cohort-19` | not_proved | not_proved | 7: 6 / — | — | — | 1.14 | 1.59 | — | 1.47 (1.06–1.82) | — |
| `cohort-20` | not_proved | not_proved | 1: 0 / — | — | — | 0.739 | 0.96 | — | 1.34 (0.955–2.39) | — |
| `cohort-21` | equivalent | proved | 9: 8 / 1 | 451 | 136 | 0.882 | 2.98 | 0.826 | 3.47 (2.55–4.83) | 0.998 (0.85–1.32) |
| `cohort-22` | equivalent | proved | 7: 7 / 0 | 0 | 0 | 0.522 | 1.01 | 0.515 | 1.87 (1.63–2.27) | 0.963 (0.81–1.63) |
| `cohort-23` | not_proved | not_proved | 4: 3 / — | — | — | 0.676 | 0.804 | — | 1.09 (0.538–1.21) | — |
| `cohort-24` | equivalent | proved | 6: 6 / 0 | 0 | 0 | 0.39 | 0.738 | 0.399 | 2.03 (1.18–3.28) | 1 (0.557–1.91) |
| `cohort-25` | equivalent | proved | 7: 7 / 0 | 0 | 0 | 0.324 | 0.691 | 0.34 | 2.01 (1.19–3.73) | 0.991 (0.704–1.28) |
| `cohort-26` | equivalent | proved | 11: 9 / 2 | 1357 | 273 | 1.28 | 5.68 | 1.5 | 4.6 (2.83–5.65) | 1.28 (0.841–2.38) |
| `cohort-27` | equivalent | proved | 8: 7 / 1 | 414 | 110 | 0.975 | 3.02 | 0.965 | 3.01 (1.87–4.02) | 0.952 (0.591–1.72) |
| `cohort-28` | equivalent | proved | 8: 8 / 0 | 0 | 0 | 0.324 | 0.644 | 0.373 | 2.03 (1.16–2.81) | 1.12 (0.585–1.74) |
| `cohort-29` | equivalent | proved | 10: 8 / 2 | 995 | 118 | 1.16 | 4.38 | 1.24 | 3.72 (2.55–4.37) | 1.07 (0.82–1.45) |
| `cohort-30` | not_proved | not_proved | 4: 3 / — | — | — | 0.999 | 1.44 | — | 1.39 (1.21–2.5) | — |
| `cohort-31` | not_proved | not_proved | 1: 0 / — | — | — | 0.952 | 1.34 | — | 1.37 (1.13–2.18) | — |
| `cohort-32` | equivalent | proved | 8: 6 / 2 | 1815 | 741 | 1.17 | 7.18 | 1.77 | 6.37 (4.6–10.6) | 1.62 (1.12–2.46) |
| `cohort-33` | equivalent | proved | 5: 5 / 0 | 0 | 0 | 0.344 | 0.653 | 0.324 | 2.07 (1.71–2.4) | 1.02 (0.555–1.4) |
| `cohort-34` | equivalent | proved | 5: 4 / 1 | 274 | 18 | 0.861 | 2.25 | 0.768 | 2.55 (1.79–4.16) | 0.884 (0.552–1.52) |
| `cohort-35` | equivalent | proved | 14: 12 / 2 | 883 | 132 | 1.32 | 4.67 | 1.33 | 3.71 (1.77–4.88) | 1.06 (0.596–1.35) |
| `cohort-36` | equivalent | proved | 6: 4 / 2 | 1590 | 639 | 1.32 | 6.68 | 1.75 | 5.1 (4.07–7.13) | 1.33 (0.928–2.09) |
| `cohort-37` | equivalent | proved | 6: 6 / 0 | 0 | 0 | 0.297 | 0.583 | 0.323 | 2.25 (1.34–3.56) | 1.11 (0.846–1.39) |
| `cohort-38` | not_proved | not_proved | 1: 0 / — | — | — | 0.829 | 0.966 | — | 1.13 (0.995–4.35) | — |
| `cohort-39` | equivalent | proved | 7: 7 / 0 | 0 | 0 | 0.46 | 0.937 | 0.477 | 1.96 (1.31–2.64) | 0.964 (0.519–1.26) |
| `dense-8` | equivalent | proved | 19: 18 / 1 | 873 | 158 | 0.801 | 3.47 | 0.969 | 4.33 (2.63–5.3) | 1.25 (0.778–1.47) |
| `dense-8-mutant` | not_proved | not_proved | 18: 17 / — | — | — | 0.806 | 1.28 | — | 1.58 (1.46–2.23) | — |
| `dense-16` | equivalent | proved | 35: 34 / 1 | 1770 | 365 | 1.19 | 5.75 | 1.64 | 4.79 (3.15–8.78) | 1.42 (0.904–2.72) |
| `dense-16-mutant` | not_proved | not_proved | 34: 33 / — | — | — | 1.23 | 2.03 | — | 1.6 (1.23–2.2) | — |
| `dense-32` | equivalent | proved | 67: 66 / 1 | 3877 | 784 | 1.79 | 10.2 | 3.31 | 5.51 (3.1–7.59) | 1.74 (1.5–2.06) |
| `dense-32-mutant` | not_proved | not_proved | 66: 65 / — | — | — | 1.82 | 3.31 | — | 1.78 (1.05–3.41) | — |
<!-- /stream-proofs:report -->

## Reading

- **Every verdict agrees.** `export` returns `proved` on each of the 33 cases that
  `verify_stream` finds `equivalent`, and `not_proved` on each of the 13 it does not prove, in
  all 15 repetitions. `check` accepts every exported bundle. No obligation was left unproved by
  the producer.
- **Bundles are deterministic.** The 15 exports of each case give the same bundle digest.
- **Few queries reach a solver.** On the 33 proved cases:
  - the graph alone decides 311 queries, and 23 are proved by LRAT;
  - 17 cases need no solver query, so their `proved` rests on the rebuilt graph alone (see the
    note's trust boundary);
  - the largest proof is `dense-32`'s: 3,877 bytes of CNF and 784 bytes of LRAT.
- **Exporting costs about 2–6x a `verify` call.** Per-case medians of `export`/`verify` on proved
  cases:
  - 16 cases with at least one solver query: median 3.94, range 2.55–6.37;
  - 17 cases without: median 2.03, range 1.87–2.25. The export then runs the execution twice,
    once to produce and once in the consumer, which is consistent with a ratio near 2.

  In absolute terms the export adds 0.29–8.4 ms per case, median 0.55 ms. The longest median
  export is 10.2 ms, on `dense-32`. On the 13 cases not proved, the export returns a
  refutation and no bundle: median 1.39, range 1.09–1.78.
- **Checking costs about one `verify` call.** Per-case medians of `check`/`verify`: median 1.05,
  range 0.841–1.74. The checker rebuilds the execution without a solver and checks each proof.
  The cases with the largest proofs cost the most: 1.74 on `dense-32`, 1.62 on `cohort-32`.

## Consequence

Lot C2 has no stop rule, so there is nothing to meet or miss. On these cases, the portable proof
for the SAT route of `anchored_stream` costs 2–6x the trusted call to export, and about 1x to
check, with every median call under 11 ms. The module stays opt-in in labs and changes no default of
`verify_stream`. Whether to promote it is the maintainer's decision.

## Limitations

- **Small cases.** One machine, one run, 46 synthetic cases. No case poses more than 67
  queries, and no median call is above 10.2 ms. Larger programs were not measured.
- **Noise.** At these durations, timer and scheduling noise are visible. The 15 ratios of one
  case can spread widely: `check`/`verify` runs from 0.557 to 1.91 on `cohort-24`.
- **Memory:** the record keeps only the cumulative peak RSS of the process, 34 MiB, imports
  included.
- **Not covered:** the ANF backend, generic channels and observed instruments, which the module
  does not support.
