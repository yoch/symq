# Performance roadmap from an external optimization review — 2026-11-29

Reference: `yoch/symq` `main@4c7bb2ec99824f9c26c4add035ad1e5894fc14de` (0.5.0.dev0, ABI 6).
This file is a plan; the status at the end says which lots have a draft PR and what each
measured. None is merged.
Owner of final approval/merges: maintainer. All work goes through reviewable PRs.

Source: an external review proposing SAT/EDA techniques (modern CDCL solvers, XOR reasoning,
FRAIG/SAT sweeping, bit-parallel simulation, algebraic+SAT hybrids, native-kernel tuning). The
review itself is not committed; its claims are restated and checked below against the code at
the reference commit.

## Purpose and claim boundary

The review's observations about the code are mostly accurate. Its expected gains (for example
"1.5x to 3x", "x100 to x1000") are not measurements of SymQ and are not repeated here. It also
misses several experiments this repository already ran and recorded as negative. This plan
therefore:

1. triages every remark against the code, open issues and archived evidence;
2. turns the surviving remarks into lots, each a *hypothesis* with a predeclared measurement and
   stop rule;
3. lists what is deliberately not planned, and the condition that would reopen it.

No lot may change a verdict. A `different` result always carries a witness replayed through
`Circuit.run` and the contract checks. An `equivalent` result comes only from canonical ZDD
equality, a solver UNSAT relative to the stated encoding, or an LRAT trace accepted by
`symq.labs.lrat_rup`. A pre-pass that finds nothing proves nothing. Every new path is opt-in.
No default, stable API or engine selection changes in the same PR as the experiment that
motivates it.

## Review triage

| Review remark | Verdict at the reference commit | Evidence | Consequence |
| --- | --- | --- | --- |
| The SAT engine is locked to Glucose 4.2 | True and deliberate: CaDiCaL and Kissat raise from `interrupt()`, so an in-process wall-clock deadline cannot be enforced; the list is probed at runtime | `src/symq/sat/encoding.py:32-58`, `src/symq/sat/_solve.py` | Lot S3: other solvers only inside the killable worker |
| "SAT 83.8 ms vs ZDD 0.7 ms vs QCEC 12.2 ms" shows SAT is slow | One development case (`kmb-gf16-original-vs-tower`). On the 12-task holdout SAT is fastest on 7; max regret 14.46x, median 1.00 | [comparative pilot](../evidence/comparative-pilot-2026-11-01.md), [strategy evidence](../evidence/strategy.md), `src/symq/strategy.py:125-141` | Not a motivation on its own (`AGENTS.md`: no claims from one circuit). Lot M0 measures where those 83.8 ms go |
| Each CX costs one Tseitin variable and four clauses | True. A bare X is already free (negated literal); a CX is one `xor_gate` | `src/symq/sat/encoding.py:175-195` | Lot S4 (research) |
| MCX controls are chained without canonical order | True: `conjunction` folds in gate order; only each binary AND key is min/max-normalized, so `mcx(a,b,c,t)` and `mcx(c,b,a,t)` share nothing | `src/symq/sat/encoding.py:168-173, 256-257`; `Gate` keeps its order, `src/symq/circuit.py:26-44` | Lot S2 |
| *(not in the review)* Contract constants are not used during encoding | True: `input_constants` become unit clauses after both circuits are encoded, so a gate controlled by a constant-zero wire is still fully encoded | `src/symq/sat/miter.py:105-106` | Lot S2 |
| No cone-of-influence slicing before the miter | True in the miter. Already measured: 0 % prunable on complete-output comparison by construction, about 5 % on dense partial-output cases (#76). A backward-cone slicer already exists in labs | `src/symq/sat/miter.py:91-119`, `src/symq/labs/classical_cone.py:221-250`, [#76](https://github.com/yoch/symq/pull/76) | Not a priority. Only as hypothesis 3 of [#210](https://github.com/yoch/symq/issues/210), where cones are partial |
| No bit-parallel simulation pre-filter | True: `Circuit.run` evaluates one input; `check_equivalence` and `check_sat_equivalence` go straight to the engine. The `truthtable` backend is exhaustively bit-parallel but capped at 18 wires and is not a pre-filter | `src/symq/circuit.py:165-187`, `src/symq/equivalence.py:115-126`, `src/symq/backends/truthtable.py` | Lot R1 |
| No XAG / FRAIG / SAT sweeping | True. The archived XAG pilot was negative (10 paired cases, geomean SSA/XAG about 0.839). Activation-literal incremental SAT was measured slower and reverted | [#76](https://github.com/yoch/symq/pull/76), [#210](https://github.com/yoch/symq/issues/210), `src/symq/sat/assumptions.py:241-243` | Deferred, with a reopening condition |
| `choose_engine` is a binary rule | True; it is never applied automatically and "reproduces always SAT" on every measured corpus | `src/symq/strategy.py:120-188`, `src/symq/verification.py:1` | Lot P1, which is item 4 of [#48](https://github.com/yoch/symq/issues/48) |
| `product_rec` always recurses four ways, no single-variable fast path | Literally true. On unequal levels the two extra products and two XORs return at their first terminal test (no cache lookup, no `tick`). A variable times a polynomial at the same level already reduces to one `xor_rec` through the terminals | `src/symq/backends/_zdd.c:720-831` | Lot Z1, a small micro-experiment; the claimed 1.5–3x is not supported |
| Lossless cache grows to about 256 MB; use a direct-mapped cache | Partly wrong. No 256 MB cap exists in code (limit `1<<31` entries, or `Budget.max_bytes`). A bounded direct-mapped lossy mode already exists (`cache_limit`) | `src/symq/backends/_zdd.c:556-714`, `src/symq/backends/zdd_native.py:69-92` | Lot Z2: a time/memory Pareto study of the default, no new code (#48 item 5) |
| No GC in the native manager | Partly. No in-place GC, by design (exported node IDs). Root-aware reconstruction exists (`collect_every`, `clone_roots`); `ReferenceChecker` refuses it to protect its stored handles | `src/symq/backends/zdd_native.py:354-435`, `src/symq/equivalence.py:155, 172`, [#56](https://github.com/yoch/symq/issues/56) | Deferred under #56's stop rule |
| DRUP-to-LRAT elaboration is quadratic | True and worse: each step repeats full passes over a database that never shrinks (deletions ignored) until a fixpoint, and keeps every unit as a hint | `src/symq/labs/lrat_export.py:20-48, 78-79` | Lot C1 |
| Packed and bitset ANF products run term by term in Python | True | `src/symq/backends/packed.py:109-135`, `src/symq/labs/bitset_anf.py:126-148` | Deferred until a profiled workload is dominated by them |
| Order heuristics: `last_use` +58x on adders, −58 % on MCX chains | True, except that the MCX figure is 1.58x slower (relative time 1.577) | `src/symq/order.py:12-18` | Already stage 1 of #48; no new lot |
| Add an SSA/XCNF route for `anchored_kraus` | Already implemented as `anchored_stream.verify_stream(backend="sat")` (AND/XOR DAG, incremental Tseitin, Glucose); no LRAT is emitted | [streaming Kraus](../labs/streaming-kraus.md), [research outlook](../labs/research-outlook-20261102.md) | Lot C2 (proofs), XCNF deferred |

## Reuse, do not rebuild

| Existing code | Contract it already supports | Use in this plan |
| --- | --- | --- |
| `benchmarks/paired.py`, `benchmarks/comparative.py` with its manifest, `benchmarks/run.py` | Paired, order-randomized, machine-checked measurements; per-trial isolation; provenance | All measurements and stop rules |
| `symq.labs.isolated_miter` and `isolated_miter_supervisor` | Killable Linux worker (`RLIMIT_AS`, `RLIMIT_CPU`, `SIGKILL` of the process group); untrusted result rechecked by the parent | Hosting non-interruptible solvers (S3) |
| `symq.labs.lrat_rup` | Standard-library-only checker for addition-only, positive-hint RUP LRAT | The only trusted proof checker; every producer stays untrusted (C1, C2, S3) |
| `symq.labs.classical_cone` | Backward cone extraction with guards | Any cone experiment, instead of a new slicer |
| `Circuit.run` and `_checked_model` in `symq.sat.miter` | Concrete witness replay against observed, restored, constant and assumption contracts | Replay of every pre-pass witness (R1) |
| `truthtable` backend | Exact, exhaustive bit-parallel oracle sharing no code with ANF products | Differential oracle for small widths (R1, S2) |
| `symq.resources.Budget` / `Guard`, `VerificationSession` | Shared deadlines and caps | Budget polling in every new loop |
| `tools/sanitize_native.py`, `SYMQ_FAULT_INJECT`, `tests/test_zdd_native.py` | ASan/UBSan, allocation fault injection, native vs pure-Python node-table equality | Any `_zdd.c` change (Z1) |

## Lot M0 — Stage profile and frozen holdout (prerequisite)

Hypothesis: the review's diagnosis ("the SAT engine is slow") conflates Python encoding, clause
loading, solver search and replay. Its fixes target different stages, and only a stage profile
can say which lots are worth running.

- Add a profiling script (for example `benchmarks/stage_profile.py`) that times separately, on the
  existing development material: validation, encoding, clause loading, solving, model extraction
  and replay for `check_sat_equivalence`; simulate, compare and `cache_info()` counters for
  `zdd-native`. No engine change.
- Corpora: the 13 comparative cases, the QCEC `dev` split and generated families (adders,
  MCX chains, GF(2^n) multipliers), equivalent and non-equivalent pairs.
- Freeze a new family holdout manifest before any lot is measured on it, disjoint from the
  explored QCEC splits (coordinate with [#44](https://github.com/yoch/symq/issues/44) and #48).
- Deliver an evidence page under `docs/evidence/` with a decision table, for example: Python
  encoding dominates on small instances → S2 and S4; solving dominates → S3; proof elaboration
  dominates proof bundles → C1.

Acceptance: stage times sum to the end-to-end time within measurement noise, with
environment, repetitions and failures recorded. No speedup is claimed by this lot.

## Lot R1 — Bit-parallel refutation pre-pass (labs, opt-in)

Hypothesis: many non-equivalent pairs (compiler mutants, uncomputation errors) can be refuted
by concrete simulation far faster than by building ANFs or a CNF. Equivalent pairs pay only
the pre-pass overhead.

- A labs module simulates N input patterns at once with Python integers: each wire holds an
  N-bit integer; X is `^= mask`, CX is `^= source`, MCX is `^=` the AND of its controls. A C
  kernel is out of scope unless this simulation itself dominates after measurement.
- Deterministic patterns: all-zero, all-one, Hamming weight 1 and 2, weight w−1 and w−2 (which
  hit an inserted wide MCX), plus a fixed-seed generator. `input_constants` are forced in every
  lane. An `assumption` is evaluated per lane and failing lanes are discarded; when none
  survives, the pre-pass reports nothing. Restored wires and `output_map` are checked like the
  miter checks them.
- A lane that differs yields a witness. It is replayed exactly as `_checked_model` does; a
  failing replay raises `InternalInconsistency`. "No difference found" is never a verdict.
- Tests:
  - lane-by-lane differential against `Circuit.run` on random circuits;
  - exhaustive agreement with the `truthtable` backend for small widths;
  - mutants: inserted rare-input MCX (the miss rate is measured and reported, not assumed),
    dropped control, swapped target, missing uncompute;
  - every contract field, deadline polling and pattern caps;
  - the pre-pass never returns `equivalent`.
- The same simulator serves hypothesis 2 of #210 (sampling legal rows before SAT).

Stop rule: adopt as a *recommended* opt-in pre-pass only with a median end-to-end gain of at
least 20 % on non-equivalent pairs, and an overhead on equivalent pairs of at most 5 % at the
median and 10 % in the worst case. Otherwise record the negative result.

## Lot S2 — Local canonicalization in the SAT encoder (options, default unchanged)

Hypothesis: cheap structural normalization shrinks the miter and lets the shared-input
structural hashing merge more of the two sides.

Three options, each behind its own `Encoder` switch and measured separately:

- (a) Fold `input_constants` during encoding. Substitute the constant literal for the wire while
  keeping the input variable (and its unit clause) for witness extraction.
- (b) Sort control literals before building the AND chain, so permuted controls hash to one
  node.
- (c) Compare a direct k-ary AND (k+1 clauses, one variable) with the current chain. The chain
  shares common prefixes between gates, so this one is genuinely uncertain.

The default encoding stays unchanged in this lot, for two reasons. Proof bundles regenerate and
hash the CNF (`symq.labs.miter_cnf`, `symq.labs.miter_proof_bundle`). And
`formal/symq_runtime/GateCNF.lean` models only binary AND/XOR clauses, so option (c) is outside
the modelled encoding. The work touches the same files as
[#193](https://github.com/yoch/symq/issues/193) (in-encoding caps), so the two should be
coordinated.

Tests: the existing SAT suites unchanged; satisfiability equivalence of each option against
the default encoding on random circuits and contracts; witness replay; deadline and cap
behaviour.

Stop rule (the #210 protocol): at least 20 % median gain end to end, with no instance more
than 10 % slower. A default change is a separate maintainer decision.

## Lot S3 — Non-interruptible solvers inside the killable worker (labs)

Hypothesis: on instances where solving dominates (from M0), a modern CDCL solver helps, and a
separate process removes the need for `interrupt()`.

- Let the isolated worker run CaDiCaL, which python-sat already ships, so no new dependency is
  needed. The deadline is enforced by `SIGKILL` of the process group, not by `interrupt()`.
- The parent replays any witness. A solver UNSAT without a checked LRAT trace is reported as
  solver-trusted, exactly as today.
- Spike: check whether python-sat exposes a proof trace for CaDiCaL that the existing
  elaboration (or a direct LRAT output) can turn into `lrat_rup` input. Otherwise Glucose stays
  the proof producer.
- Kissat and CryptoMiniSat are not covered here: neither is reachable through the current
  extra with a usable interrupt, and a new extra is a separate decision (see S4).

Measurement must include worker start-up, which the comparative pilot measured at 0.1–0.2 s of
wall time per trial. This lot can only pay off on hard instances.

Stop rule: a median gain of at least 20 % on the M0 "solving dominates" set, with no regression
of more than 10 % on that set; otherwise negative.

## Lot S4 — Affine and XOR structure before SAT (research)

Hypothesis: runs of X/CX gates can be kept as parity sets over defined literals and
materialized only where a nonlinear gate reads them or an output is compared, so equal parity
forms on both sides of the miter coincide before solving.

- Gate: M0 shows that XOR-heavy encoding matters, and the archived XAG report (#75/#76) has been
  read. The PR must state how the encoding differs from the negative pilot.
- Optional variant: native XOR clauses for a solver with Gauss–Jordan elimination
  (CryptoMiniSat via `pycryptosat`), only as a new optional extra after a licence and
  packaging check, and only inside the killable worker.
- Same 10 paired cases as the archived pilot, plus the frozen holdout.

Stop rule: geometric-mean gain of at least 1.2x on the paired cases, with no case more than
10 % slower; otherwise record as a second negative result and close the line.

## Lot C1 — Faster untrusted DRUP-to-LRAT elaboration (labs)

Hypothesis: proof export is limited by the elaborator, not the checker.

- Replace the fixpoint rescans in `_rup_hints` with two-watched-literal unit propagation.
- Apply deletions to the elaborator's search database. The emitted trace stays addition-only;
  this changes only which clauses are searched.
- Elaborate backwards from the empty clause (as drat-trim's backward mode does), so only lemmas
  in the core are elaborated, and keep only hints that propagation actually uses.
- `symq.labs.lrat_rup` is unchanged, so the trusted base does not move. The existing LRAT
  suites, including the adversarial ones, must pass unchanged. On random and miter CNFs, both
  old and new traces must be accepted by the kernel.

Stop rule: at least 2x median reduction of elaboration time on the miter proof corpus; cases
that previously exceeded their limits are reported separately, not averaged in.

## Lot C2 — LRAT for the streaming Kraus SAT route (labs, optional)

Hypothesis: the `anchored_stream` SAT backend can export the same portable proofs as the
classical miter, so its UNSAT answers stop trusting the solver.

- Reuse the C1 producer and `lrat_rup`. Bind each proof to its exact obligation, as
  [#167](https://github.com/yoch/symq/issues/167) requires.
- Report proof overhead and unsupported obligations explicitly.

## Lot Z1 — Specialize unequal-level branches of `product_rec` (native micro-experiment)

Hypothesis: replacing the four-way recursion on unequal levels by two products and one XOR, as
`xor_rec` already does, saves a measurable constant. The saved calls are terminal returns, so
the expected effect is small.

- Oracle: node tables identical to the pure-Python ZDD (`tests/test_zdd_native.py`).
- Required: ASan/UBSan, fault injection and an ABI review.

Stop rule: at least 5 % median gain on `simulate` over the native corpus with no case slower,
otherwise abandon. #48 asks to stop micro-tuning when representation or order dominates.

## Lot Z2 — The cache default as a Pareto decision (measurement only)

- Measure the lossless cache against `cache_limit` from 2^16 to 2^22 entries, in time and RSS,
  on development and holdout families, including memory-bound cases.
- No new code. Any default change is a maintainer decision under #48 item 5.

## Lot P1 — Bounded exact escalation (#48 item 4)

Hypothesis: a staged portfolio removes the regret of the binary rule without a learned
selector.

- Stages, in order:
  1. the R1 pre-pass;
  2. the `linear` backend when no gate has two or more controls;
  3. `zdd-native` under a small `max_nodes` / `max_seconds` budget;
  4. SAT.
- Each stage is decisive with exact evidence, or it reports resource-exceeded or inconclusive
  and hands over.
- All stage and conversion costs are reported.
- Explicit opt-in: `verification.py` performs no automatic engine selection, and
  `docs/stability.md` keeps the engine choice outside the interface.

Prerequisites: M0, R1, and S2 or S3 results. The stages and their budgets are frozen before
the holdout is measured.

Stop rule: lower maximum regret than both "always SAT" and "always zdd-native" on the frozen
holdout, with median regret no worse than either.

## Deferred / not planned

| Item | Why not now | Reopen when |
| --- | --- | --- |
| In-place mark-and-sweep GC in `_zdd.c` | Node IDs are exported; root-aware rebuild already exists (#56, #107) | Profiling shows dead nodes, not live diagrams, dominate memory on a realistic family |
| FRAIG / SAT sweeping on a shared XAG | XAG pilot negative (#76); activation-literal incremental SAT slower (#210) | R1 signatures exist and M0 shows solver search dominating on structurally close equivalent pairs |
| C or AVX2 simulator | Not needed before R1 is measured | R1 is adopted and its Python simulation dominates its own cost |
| C kernel for `packed` / `bitset_anf` | No profiled workload is dominated by them | A measured workload is |
| General cone-of-influence pre-pass | Measured 0–5 % prunable (#76) | A corpus with genuinely partial observation shows otherwise |
| Variable-order heuristics | Already tracked as #48 stage 1 | — |
| XCNF for `anchored_kraus` | The SAT route exists; proofs (C2) come first | C2 lands and the S4 XOR variant is positive |

## Sequencing

1. M0 first.
2. R1, S2 and C1 are independent and can run in parallel after M0.
3. S3 after M0 identifies solve-dominated instances.
4. P1 after R1 and S2/S3.
5. S4 after M0 and the archive read.
6. C2 after C1.
7. Z1 and Z2 are low priority and independent.

## Common gates

- Branch from a revalidated `main` SHA; one Draft PR per lot; no merge, release, or stable or
  default API change without separate maintainer authorization.
- New optimizations ship with differential tests against a simple reference, mutation tests,
  resource guards and reproducible benchmarks (`AGENTS.md`).
- Development and holdout material stay disjoint; historical measurements are not relabeled as
  holdout.
- At least 15 paired repetitions where meaningful, with distributions, conversion overhead,
  memory and every failure reported. No claim rests on a single circuit.
- Mandatory tests run with zero unexpected skips; native, pure-Python and no-SAT installations
  stay green.
- CI passing, semantic correctness, reproducibility and comparative performance are reported
  as separate claims.

## Protocol amendment — 2026-11-30

This amendment is declared, committed and pushed **before** any measurement of the lots it
covers: S3, S4, Z1, Z2 and P1. The decisions already recorded for R1 and S2 stand and are not
re-read under it.

**Worst-case condition bounded by an A/A arm.** In lot S2's run, the `reference` arm emitted
exactly the default CNF, yet 2 of its 46 case ratios exceeded 1.10. A fixed 1.10 worst-case bound
is therefore within the measurement's own noise at 15 repetitions. From now on:

- Every paired measurement of S3, S4, Z1 and P1 includes an A/A arm: the baseline run a second
  time under another name, interleaved like the other arms.
- A case counts as "slower" only if its ratio exceeds both 1.10 and the worst A/A case ratio of
  the same run.
- Median conditions are unchanged.

**S3: the solve-dominated set is fixed now.** It is taken from the M0 record
([#303](https://github.com/yoch/symq/pull/303)): the SAT cells of class `search` whose staged
median is at least 50 ms. That gives eight cells:

- `gf2n-impl-n6-equiv` and `gf2n-impl-n6-rare`;
- the w20 and w32 `random-variant` pairs, `-equiv` and `-rare`;
- `kmb-gf16-original-vs-tower` and `kmb-gf64-original-vs-tower`.

The arms are in-process Glucose (`check_sat_equivalence`), isolated Glucose, isolated CaDiCaL,
and A/A. The rule is: median ratio of the isolated arm to in-process Glucose ≤ 0.80 on that set,
with the A/A-bounded worst case.

**S4: cases and rule.** The archived pilot's ten cases cannot be reproduced exactly: their
loaders lived only in the pilot script, and the generators have changed since. S4 therefore uses:

- the 36 development pairs of `benchmarks/perf_families_manifest.json`;
- the 9 classical comparative development cases.

The rule is a geometric-mean gain of at least 1.2x, with the A/A-bounded worst case. A holdout
run follows only if the development run meets the rule.

**Z1: corpus and procedure** (added 2026-11-30, before any Z1 measurement). The lot's "native
corpus" is:

- **Corpus:** the `dev` and `synthetic` splits of the QCEC manifest that `benchmarks/quick.py`
  reads. Its `holdout` and `extension` splits stay reserved, as the manifest declares.
- **Measured:** the `simulate` workload of `zdd-native`.
- **Builds:** base `main` @ `4c7bb2e`; head the lot's branch.
- **Rounds:** 15 rounds of `benchmarks/z1_rounds.sh`, with 5 repetitions per `quick.py` call.
  Each round runs three arms in an order rotated every round: base, head, and base again for
  the A/A arm.
- **Decision:** `benchmarks.z1_decision` pools each cell as `benchmarks.paired.ratios` does: per
  side, the minimum over rounds of the per-round medians.
- **Exclusions:** a cell that is not `ok` in every record is left out of the rule and reported
  as a failure case. In the smoke run, `cuccaro_24` and `random_14x90_1` time out at 5 s in
  every arm.
- **Rule:** unchanged. The median gain must be at least 5 %, and no cell may be slower than
  max(1.10, worst A/A ratio).

**Z2: grid and recommendation rule.**

- Grid: the lossless cache, and `cache_limit` at 2^16, 2^18, 2^20 and 2^22 entries.
- Pairs: the development pairs and the comparative cases, in the default identity order, plus
  `order="auto"` as information.
- A limit L becomes a *recommended* default only if all three hold:
  - median time ≤ 1.05x lossless;
  - A/A-bounded worst case;
  - at least 20 % lower peak RSS on the cases whose lossless cache grows beyond L.

  Otherwise lossless stays recommended. The default itself remains the maintainer's decision.

**P1: frozen policy and confirmatory rule.** The parameters below are chosen from the M0 and R1
development records and frozen here:

1. Run the bit-parallel pre-pass only if left plus right gates ≥ 150. This excludes the small
   cells, where R1's overhead failed.
2. Run `linear` if every gate has at most 2 qubits.
3. Run `zdd-native` with `order="auto"`, `max_nodes=1_000_000` and at most 0.25 s.
4. Run SAT on the remaining deadline.

The whole call has a 5 s budget per pair, and every stage either decides with exact evidence or
hands over. The baselines are SAT alone, `zdd-native` in identity order alone, and `zdd-native`
with `order="auto"` alone.

The regret of a pair is its time over the best of the four strategies, with censored trials
counted at 5 s. P1 is adopted as a recommended opt-in only if both hold:

- its maximum regret is strictly below each baseline's;
- its median regret is no higher than any baseline's.

A development run is informative only. The decision is a **single** run on the 27 frozen holdout
pairs of `benchmarks/perf_families_manifest.json`, the first and only time they are timed for
P1. It happens after the policy commit.

## Status — 2026-12-15

Each lot was a draft PR. Its outcome is a 15-repetition run on one idle machine, read against the
stop rule above or, from S3 on, the protocol amendment. Every run is on development material,
except P1's single confirmatory holdout run.

The decisions below were taken on 2026-12-15 with an independent reviewer, who agreed with each.
The rule decides: a lot whose rule failed is closed, even when part of its result looks useful.
Keeping such a module "for its capability" would re-read the rule after the fact; a capability
goal would be a new lot with its own criteria. A closed PR keeps its branch, so its measured
commit and record stay reachable; the full rule and outcome are in its description.

| Lot | PR | Outcome | Decision |
| --- | --- | --- | --- |
| M0 | [#303](https://github.com/yoch/symq/pull/303) | Families frozen: 36 development and 27 holdout pairs. On 45 development cells, SAT time is search on 37, and on all 17 equivalent pairs. Validation, encoding and loading together take at most 4.6 ms. `zdd-native` is sub-millisecond, or limited by one exploding diagram. | **Merged.** Infrastructure that Z2, C2 and any later lot reuse. |
| R1 | [#304](https://github.com/yoch/symq/pull/304) | Stop rule **not met**. SAT refutes 23/24 different pairs, median ratio 0.145, but two millisecond-scale equivalent cells exceed the 1.10 worst-case bound. `zdd-native` fails all three conditions. | **Closed.** Measured at `dd8809f`; record `refutation-prepass.json`, SHA-256 `aa3863fd…`. |
| S2 | [#306](https://github.com/yoch/symq/pull/306) | Stop rule **not met** by any of the eight combinations: median case ratio 0.975–1.028, with large but confined gains. The `reference` arm, which emits the identical CNF, itself has 2 of 46 cases above 1.10: the worst-case condition sits near the noise floor. | **Closed.** Measured at `6ee01dc`; record `encoder-options.json.gz`, SHA-256 `34cdf14d…`. |
| C1 | [#305](https://github.com/yoch/symq/pull/305) | Stop rule **met**: median elaboration ratio 0.0378 over the 8 miter formulas, all 495 traces accepted by the kernel as of the measured commit `6fd1ba1`. #313 has since changed `lrat_rup.Meter`, which both arms share; the run was not repeated. | **Merged.** |
| S3 | [#309](https://github.com/yoch/symq/pull/309) | Stop rule **not met**: isolated CaDiCaL's median ratio is 1.431 on the 8 solve-dominated cells, against at most 0.80. 5 of 8 cells are slower than the 1.100 bound. The worker's start-up and transport cost 48–56 ms per call. | **Closed**; the worker is not on `main`. Measured at `2713875`; record `isolated-solvers.json`, SHA-256 `54936d98…`. |
| S4 | [#310](https://github.com/yoch/symq/pull/310) | Stop rule **not met**. The geometric-mean gain is 3.57x for both policies, against 1.2x required. But `qcec-rd73-final-x-mutant` (0.90 ms) is above the 1.150 A/A bound: 1.260 with `whole`, 1.200 with `nearest`. No holdout run, as declared. | **Closed**; the line is closed. Measured at `cd2f7b5`; record `parity-encoding.json`, SHA-256 `9bea02d5…`. |
| C2 | [#311](https://github.com/yoch/symq/pull/311) | No stop rule. All 46 verdicts agree, and every bundle is accepted and deterministic. Per-case median export/verify is 1.87–6.37x on the proved cases, and check/verify 0.841–1.74x. Every median call takes under 11 ms. | **Merged** (labs, opt-in, no default changed). |
| Z1 | [#312](https://github.com/yoch/symq/pull/312) | Stop rule **not met**: median gain −1.7 %, against at least 5 %. `c2_181` is at 1.117, above the 1.100 bound. Results, node ids and misses are identical to the base. | **Closed**; #313 left this C change to this decision. Measured at `680e92b` against `4c7bb2e`; record `z1-rounds.tar.gz`, SHA-256 `ee27f957…`. |
| Z2 | [#307](https://github.com/yoch/symq/pull/307) | **No limit recommended**; the lossless cache stays. Every limit leaves trials of the Cuccaro n12 pairs (identity order) undecided in 5 s. At 2^22 that is 3 of 15 trials of one pair, with peak RSS cut from about 800 to 125 MiB. With `order="auto"`, no cache grows beyond 2^18. Read once at `c42f9f3`, before #313 (`da45f56`) made the bounded cache keep its entries when it grows; not read on the current code. | **Merged** (harness and evidence; no engine code). |
| P1 | [#308](https://github.com/yoch/symq/pull/308) | Rule **not met** on the single holdout run. The maximum regret is 2.619, against at least 6,979 for every baseline. The median regret is 1.392, above `zdd_auto`'s 1.314. The development run, which is informative, is not met either: 1.498 against `zdd_identity`'s 1.000. The 27 holdout pairs were timed once, SAT and ZDD baselines included: the holdout is consumed. | **Closed**; the policy is not on `main`. Measured at `653189c`; records `escalation-development.json` and `escalation-holdout.json`, SHA-256 `4bd76e8f…` and `a0414ae2…`. |

In sum, C1 is the only lot that met its rule; M0 and C2 have no rule. R1, S2, S3, S4, Z1, Z2
and P1 did not meet theirs, and each result is reported as negative. M0, C1, C2 and Z2 are
merged; the six others are closed.

Still open, each needing its own rule declared before measuring:
- Z2 read again on the current bounded cache;
- S4 restricted to smaller formulas;
- a core-first, backward LRAT elaboration after C1.

Related open issues: #44, #46, #48, #167, #193, #210. This plan adds no code, no dependency and
nothing from a private project.
