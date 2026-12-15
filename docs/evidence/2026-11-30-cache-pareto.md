# Native ZDD cache, lossless or bounded: time, memory and recommendation rule — 2026-11-30

Lot Z2 of the [performance roadmap](https://github.com/yoch/symq/pull/302). The native core
caches every XOR and product it computes. By default that cache is lossless: it grows as long as
the computation needs it. `cache_limit=n` makes it a direct-mapped cache of at most `n` entries.
A dropped entry is recomputed to the same hash-consed node, so a bound changes the cost of a
check, never its result. This page measures that cost against the memory it saves, and reads the
recommendation rule declared before the run. **No limit meets the rule: the lossless cache stays
the recommended default.** The lot changes no engine code.

## Record and protocol

- **Record:** [`data/2026-11-30-cache-pareto/cache-pareto.json.gz`](data/2026-11-30-cache-pareto/cache-pareto.json.gz),
  the gzip of the JSON the harness wrote. Its SHA-256 is in
  [`data/2026-11-30-cache-pareto/SHA256SUMS`](data/2026-11-30-cache-pareto/SHA256SUMS).
- **Measured tree:**
  - commit `c42f9f3bb84a8a26c84d800564b331cb9a97c904`, clean;
  - native core ABI 6, binary SHA-256 `1b40e99f5e84…`;
  - python-sat 1.9.dev25, CPython 3.13.18.
- **Machine:** the one used for the [stage profile](2026-11-29-stage-profile.md), an Intel Xeon
  at 2.10 GHz with 4 CPUs and 16 GiB.
- **Run:** 2026-11-30, from 03:50:20 to 05:07:18 UTC. It ran in a serial series after the S3, S4
  and Z1 runs, with no other measurement or test running.
- **Command:** `python -m benchmarks.cache_pareto --orders identity auto --output cache-pareto.json`.
- **Pairs:**
  - the 36 development pairs of `benchmarks/perf_families_manifest.json`;
  - the 9 classical comparative development cases.

  The frozen holdout was not run.
- **Arms:**
  - `lossless`, the default;
  - `lossless_aa`, the same configuration again, as the A/A arm;
  - one arm per `cache_limit` of the declared grid: 2^16, 2^18, 2^20 and 2^22 entries.

  Every arm runs in the default identity order, on which the rule is read, and with
  `order="auto"`, as information.
- **Trials:** 15 repetitions. Each repetition runs every (pair, order, arm) trial in an order
  shuffled by seed `2026113001`, 8,100 trials in all. Each trial is a fresh process
  (`run_isolated`) that rebuilds its pair from the frozen manifest and checks its digests. Its
  peak RSS is therefore its own.
- **Budgets per trial:** 5 s and 4,000,000 nodes, under hard limits of 35 s wall time and 3 GiB.
- **Verdicts:** every decided verdict matched the frozen label; a mismatch would have aborted
  the run.

The rule is the amendment's, as `benchmarks.cache_pareto.decision` implements it. That function
was committed with the harness before the run.
- A pair enters the rule if the `lossless` arm decided all 15 of its trials. Its ratio is the
  median time of the arm over that of `lossless`. If the arm did not decide all 15 trials, the
  ratio is infinite.
- A limit L is recommended only if all three hold:
  - the median ratio is at most 1.05;
  - no ratio is above max(1.10, the worst `lossless_aa` ratio);
  - over the pairs whose lossless cache grows beyond L, the median peak-RSS ratio is at most
    0.80. At least one such pair, decided in every trial by the arm, must exist.

## Outcome

The block below is `benchmarks.cache_pareto.report` of the record.
`tests/test_cache_pareto.py` regenerates it and checks the record's checksum. In the per-case
table, each cell gives three figures:
- the median time in ms;
- the median peak RSS in MiB;
- the largest cache capacity, in entries, over the trials.

`censored k` means that k of the 15 trials did not decide.

<!-- cache-pareto:report -->
### Order `identity` (A/A worst 1.118, worst-case bound 1.118)

| arm | cases | median time ratio | worst time ratio | cases with cache beyond limit | median peak-RSS ratio there | recommended |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| limit-2^16 | 39 | 0.989 | inf | 9 | 1.000 | no |
| limit-2^18 | 39 | 0.999 | inf | 4 | 0.874 | no |
| limit-2^20 | 39 | 0.997 | inf | 3 | — | no |
| limit-2^22 | 39 | 0.984 | inf | 3 | 0.158 | no |

### Order `auto` (A/A worst 1.125, worst-case bound 1.125)

| arm | cases | median time ratio | worst time ratio | cases with cache beyond limit | median peak-RSS ratio there | recommended |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| limit-2^16 | 39 | 0.979 | 1.100 | 3 | 0.996 | no |
| limit-2^18 | 39 | 0.987 | 1.169 | 0 | — | no |
| limit-2^20 | 39 | 0.964 | 1.052 | 0 | — | no |
| limit-2^22 | 39 | 0.975 | 1.135 | 0 | — | no |

### Per case (identity order): median ms / median peak RSS MiB / cache entries

| case | lossless | lossless_aa | limit-2^16 | limit-2^18 | limit-2^20 | limit-2^22 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `borrowed-dirty-missing-uncompute` | 0.0933 / 32 / 2048 | 0.0942 / 33 / 2048 | 0.102 / 33 / 2048 | 0.0995 / 33 / 2048 | 0.102 / 32 / 2048 | 0.0953 / 33 / 2048 |
| `borrowed-dirty-roundtrip` | 0.101 / 33 / 2048 | 0.0895 / 33 / 2048 | 0.1 / 33 / 2048 | 0.0865 / 32 / 2048 | 0.0944 / 33 / 2048 | 0.0909 / 32 / 2048 |
| `cuccaro-variant-n12-seed23-equiv` | 3.38e+03 / 800 / 33554432 | 3.32e+03 / 800 / 33554432 | censored 15 | censored 3 | censored 8 | 2.66e+03 / 125 / 4194304 |
| `cuccaro-variant-n12-seed23-mutant` | 3.77e+03 / 807 / 33554432 | 3.82e+03 / 807 / 33554432 | censored 15 | censored 15 | censored 15 | 3.59e+03 / 129 / 4194304 |
| `cuccaro-variant-n12-seed23-rare` | 3.92e+03 / 802 / 33554432 | 3.83e+03 / 802 / 33554432 | censored 15 | censored 15 | censored 15 | censored 3 |
| `cuccaro-variant-n4-seed15-equiv` | 0.192 / 33 / 2048 | 0.197 / 33 / 2048 | 0.19 / 33 / 2048 | 0.182 / 33 / 2048 | 0.191 / 32 / 2048 | 0.191 / 33 / 2048 |
| `cuccaro-variant-n4-seed15-mutant` | 0.299 / 33 / 2048 | 0.334 / 33 / 2048 | 0.319 / 33 / 2048 | 0.292 / 33 / 2048 | 0.297 / 33 / 2048 | 0.309 / 33 / 2048 |
| `cuccaro-variant-n4-seed15-rare` | 0.375 / 33 / 2048 | 0.361 / 33 / 2048 | 0.327 / 33 / 2048 | 0.324 / 33 / 2048 | 0.316 / 33 / 2048 | 0.368 / 33 / 2048 |
| `cuccaro-variant-n8-seed19-equiv` | 8.59 / 33 / 131072 | 8.83 / 33 / 131072 | 8.51 / 33 / 65536 | 8.24 / 33 / 65536 | 8.43 / 33 / 65536 | 8.08 / 33 / 65536 |
| `cuccaro-variant-n8-seed19-mutant` | 9.17 / 33 / 131072 | 9.26 / 33 / 131072 | 8.19 / 33 / 65536 | 8.6 / 33 / 65536 | 8.37 / 33 / 65536 | 8.48 / 33 / 65536 |
| `cuccaro-variant-n8-seed19-rare` | 37.4 / 38 / 524288 | 36 / 38 / 524288 | 15.6 / 33 / 65536 | 17.8 / 33 / 131072 | 18.5 / 33 / 131072 | 18.6 / 33 / 131072 |
| `gf2n-impl-n3-equiv` | 0.118 / 33 / 2048 | 0.114 / 33 / 2048 | 0.112 / 33 / 2048 | 0.115 / 33 / 2048 | 0.106 / 33 / 2048 | 0.107 / 33 / 2048 |
| `gf2n-impl-n3-mutant` | 0.149 / 33 / 2048 | 0.152 / 33 / 2048 | 0.147 / 33 / 2048 | 0.153 / 33 / 2048 | 0.151 / 33 / 2048 | 0.16 / 33 / 2048 |
| `gf2n-impl-n3-rare` | 0.163 / 33 / 2048 | 0.177 / 33 / 2048 | 0.184 / 33 / 2048 | 0.175 / 33 / 2048 | 0.181 / 33 / 2048 | 0.182 / 32 / 2048 |
| `gf2n-impl-n4-equiv` | 0.137 / 32 / 2048 | 0.136 / 33 / 2048 | 0.139 / 33 / 2048 | 0.139 / 33 / 2048 | 0.138 / 33 / 2048 | 0.136 / 33 / 2048 |
| `gf2n-impl-n4-mutant` | 0.197 / 33 / 2048 | 0.187 / 33 / 2048 | 0.204 / 33 / 2048 | 0.208 / 33 / 2048 | 0.196 / 33 / 2048 | 0.194 / 33 / 2048 |
| `gf2n-impl-n4-rare` | 0.223 / 33 / 2048 | 0.209 / 33 / 2048 | 0.205 / 33 / 2048 | 0.214 / 33 / 2048 | 0.24 / 33 / 2048 | 0.22 / 33 / 2048 |
| `gf2n-impl-n6-equiv` | 0.222 / 33 / 2048 | 0.21 / 33 / 2048 | 0.209 / 33 / 2048 | 0.224 / 33 / 2048 | 0.231 / 33 / 2048 | 0.203 / 32 / 2048 |
| `gf2n-impl-n6-mutant` | 0.364 / 33 / 2048 | 0.348 / 33 / 2048 | 0.338 / 33 / 2048 | 0.34 / 33 / 2048 | 0.358 / 33 / 2048 | 0.342 / 33 / 2048 |
| `gf2n-impl-n6-rare` | 0.371 / 33 / 2048 | 0.385 / 33 / 2048 | 0.366 / 33 / 2048 | 0.371 / 33 / 2048 | 0.38 / 32 / 2048 | 0.361 / 33 / 2048 |
| `kmb-gf16-original-vs-tower` | 0.2 / 33 / 2048 | 0.211 / 33 / 2048 | 0.201 / 32 / 2048 | 0.201 / 33 / 2048 | 0.207 / 33 / 2048 | 0.205 / 33 / 2048 |
| `kmb-gf16-target-flip-mutant` | 0.317 / 33 / 2048 | 0.335 / 32 / 2048 | 0.314 / 33 / 2048 | 0.319 / 33 / 2048 | 0.337 / 32 / 2048 | 0.322 / 33 / 2048 |
| `kmb-gf64-original-vs-tower` | 0.338 / 32 / 2048 | 0.323 / 33 / 2048 | 0.32 / 33 / 2048 | 0.306 / 32 / 2048 | 0.319 / 33 / 2048 | 0.304 / 33 / 2048 |
| `mcx-cascade-seed29-width8-equiv` | 0.113 / 33 / 2048 | 0.118 / 33 / 2048 | 0.116 / 33 / 2048 | 0.117 / 32 / 2048 | 0.116 / 33 / 2048 | 0.123 / 33 / 2048 |
| `mcx-cascade-seed29-width8-mutant` | 0.158 / 33 / 2048 | 0.161 / 32 / 2048 | 0.165 / 33 / 2048 | 0.153 / 33 / 2048 | 0.172 / 33 / 2048 | 0.16 / 33 / 2048 |
| `mcx-cascade-seed29-width8-rare` | 0.154 / 33 / 2048 | 0.166 / 33 / 2048 | 0.165 / 33 / 2048 | 0.161 / 33 / 2048 | 0.163 / 32 / 2048 | 0.161 / 32 / 2048 |
| `mcx-cascade-seed37-width16-equiv` | 0.155 / 33 / 2048 | 0.168 / 33 / 2048 | 0.172 / 33 / 2048 | 0.166 / 33 / 2048 | 0.163 / 33 / 2048 | 0.165 / 33 / 2048 |
| `mcx-cascade-seed37-width16-mutant` | 0.229 / 33 / 2048 | 0.222 / 33 / 2048 | 0.222 / 33 / 2048 | 0.229 / 33 / 2048 | 0.232 / 33 / 2048 | 0.229 / 33 / 2048 |
| `mcx-cascade-seed37-width16-rare` | 0.236 / 33 / 2048 | 0.251 / 33 / 2048 | 0.24 / 33 / 2048 | 0.247 / 33 / 2048 | 0.237 / 33 / 2048 | 0.237 / 33 / 2048 |
| `mcx-cascade-seed45-width24-equiv` | 0.224 / 33 / 2048 | 0.227 / 33 / 2048 | 0.22 / 32 / 2048 | 0.229 / 33 / 2048 | 0.235 / 33 / 2048 | 0.22 / 33 / 2048 |
| `mcx-cascade-seed45-width24-mutant` | 0.336 / 33 / 2048 | 0.338 / 32 / 2048 | 0.324 / 33 / 2048 | 0.33 / 33 / 2048 | 0.321 / 33 / 2048 | 0.336 / 33 / 2048 |
| `mcx-cascade-seed45-width24-rare` | 0.372 / 33 / 2048 | 0.346 / 33 / 2048 | 0.312 / 33 / 2048 | 0.371 / 33 / 2048 | 0.329 / 33 / 2048 | 0.358 / 33 / 2048 |
| `qcec-rd73-commuting-variant` | 0.216 / 33 / 2048 | 0.214 / 33 / 2048 | 0.217 / 32 / 2048 | 0.22 / 33 / 2048 | 0.207 / 33 / 2048 | 0.208 / 32 / 2048 |
| `qcec-rd73-final-x-mutant` | 0.324 / 32 / 2048 | 0.29 / 33 / 2048 | 0.321 / 33 / 2048 | 0.318 / 33 / 2048 | 0.313 / 33 / 2048 | 0.305 / 33 / 2048 |
| `random-variant-gates120-seed32-width20-equiv` | censored 15 | censored 15 | censored 15 | censored 15 | censored 15 | censored 15 |
| `random-variant-gates120-seed32-width20-mutant` | censored 15 | censored 15 | censored 15 | censored 15 | censored 15 | censored 15 |
| `random-variant-gates120-seed32-width20-rare` | censored 15 | censored 15 | censored 15 | censored 15 | censored 15 | censored 15 |
| `random-variant-gates200-seed33-width32-equiv` | censored 15 | censored 15 | censored 15 | censored 15 | censored 15 | censored 15 |
| `random-variant-gates200-seed33-width32-mutant` | censored 15 | censored 15 | censored 15 | censored 15 | censored 15 | censored 15 |
| `random-variant-gates200-seed33-width32-rare` | censored 15 | censored 15 | censored 15 | censored 15 | censored 15 | censored 15 |
| `random-variant-gates60-seed31-width12-equiv` | 26 / 32 / 262144 | 26.6 / 33 / 262144 | 17.8 / 33 / 65536 | 21.4 / 33 / 131072 | 21.9 / 33 / 131072 | 22.8 / 33 / 131072 |
| `random-variant-gates60-seed31-width12-mutant` | 25.3 / 33 / 262144 | 25.3 / 33 / 262144 | 18.9 / 33 / 65536 | 22 / 33 / 131072 | 22.7 / 33 / 131072 | 21.3 / 33 / 131072 |
| `random-variant-gates60-seed31-width12-rare` | 32.6 / 33 / 262144 | 33.9 / 33 / 262144 | 22.2 / 33 / 65536 | 26.8 / 33 / 131072 | 26.3 / 33 / 131072 | 27.1 / 33 / 131072 |
| `uncompute-nonlinear-missing-gate` | 0.105 / 32 / 2048 | 0.0961 / 33 / 2048 | 0.103 / 33 / 2048 | 0.102 / 33 / 2048 | 0.103 / 33 / 2048 | 0.112 / 32 / 2048 |
| `uncompute-nonlinear-roundtrip` | 0.0931 / 33 / 2048 | 0.0919 / 33 / 2048 | 0.0819 / 33 / 2048 | 0.094 / 33 / 2048 | 0.0929 / 33 / 2048 | 0.0878 / 33 / 2048 |
<!-- /cache-pareto:report -->

## Reading

- **No limit is recommended, in either order.** In identity order every limit fails the
  worst-case condition, because it leaves some trials of the Cuccaro n12 pairs undecided:
  - 2^16, 2^18 and 2^20 also fail the memory condition. Their median peak-RSS ratios are 1.000,
    0.874 and none: at 2^20 no pair beyond the limit was decided in every trial;
  - 2^22 fails on the worst case alone. 3 of the 15 trials of
    `cuccaro-variant-n12-seed23-rare` do not decide in 5 s, while `lossless` decides all 15, in
    at most 4.6 s. Its median time ratio is 0.984 and its median peak-RSS ratio 0.158.
- **Memory is at stake on one family only.** Only the three Cuccaro n12 pairs, in identity
  order, grow a cache that dominates the process: 2^25 entries, 512 MiB, and a peak RSS of
  about 800 MiB. Elsewhere the largest lossless cache holds 8 MiB, on
  `cuccaro-variant-n8-seed19-rare`, and every peak RSS is within 6 MiB of the 32 MiB of a fresh
  process. The memory condition can only be met on that family.
- **There, a bound trades time for memory.** At 2^22, a 64 MiB cache, peak RSS falls to about
  125 MiB:
  - the equivalent pair is faster, 2.66 s against 3.38 s;
  - the mutant pair decides in a median 3.59 s against 3.77 s;
  - the rare pair decides closer to the budget, a median 4.36 s over the 12 trials that
    decide.

  Smaller limits recompute more. At 2^16 none of the three pairs decides in 5 s; at 2^18 and
  2^20, only some trials of the equivalent pair do.
- **On mid-size pairs every limit is faster.** On `cuccaro-variant-n8-seed19-rare` and the three
  width-12 random pairs, the bounded arms take 16–27 ms against 25–37 ms for `lossless`. The
  record keeps cache capacities and misses, but does not isolate the cause. These pairs do not
  move the rule: the median time ratio stays between 0.984 and 0.999.
- **The structural order removes the explosion.** With `order="auto"`:
  - the Cuccaro n12 pairs decide in 0.7–1.1 ms with a cache of 8,192 entries;
  - no lossless cache grows beyond 2^18;
  - the one limit with pairs beyond it, 2^16, saves no memory: median peak-RSS ratio 0.996.

  The variable-order policy ([#48](https://github.com/yoch/symq/issues/48)) and the bounded
  escalation of lot P1 take that route.
- **Failure cases.** Six pairs exceed the 4,000,000-node budget in every trial, in every arm and
  both orders: the width-20 and width-32 random variants. They are out of the rule. In identity
  order the bounded arms also reach the 5 s deadline, all on the Cuccaro n12 pairs: 45, 33, 38
  and 3 trials at 2^16, 2^18, 2^20 and 2^22.

## Consequence

The predeclared reading is that **the lossless cache stays recommended**. This lot changes no
default and no engine code.

The 2^22 limit fails on 3 trials near the budget. That is the rule's outcome, not a reason to
re-read it. Two options would each need a decision first:
- a bounded cache for the identity-order explosion, as a new lot with its own rule;
- relying on `order="auto"`.

That choice belongs to the maintainer.

## Limitations

- **Coverage:** one machine, one run, 45 development pairs. The holdout was not run.
- **Memory:** peak RSS is the trial process's high-water mark (`ru_maxrss`). It includes about
  32 MiB of interpreter and imports.
- **Measured call:** only `simulate` and comparison of the two diagrams on `zdd-native`. Other
  engines and workloads were not measured.
- **Grid:** only the four declared limits.
- **Bounded cache changed since (note of 2026-12-15).** The rule was read once, at commit
  `c42f9f3`, on the bounded cache as it was then. In that version, growing the table dropped
  every entry. [#313](https://github.com/yoch/symq/pull/313) (`da45f56`) now copies the entries
  into the grown table. That changes the work and misses of every bounded arm, and the lossless
  baseline does not change. The 2^22 arm failed on 3 censored trials of one pair near the
  budget, so its verdict could differ on the current code. The rule has not been read on it.
  Reading it there is a new measurement, to be declared before it is run; it remains open.
