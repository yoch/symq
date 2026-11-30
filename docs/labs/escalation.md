# Bounded exact escalation across engines

Research module `symq.labs.escalation` (no API promise), lot P1 of the
[performance roadmap](https://github.com/yoch/symq/pull/302).

## What it does

`verify_escalating(left, right, contract=None, budget=None, *, policy=FROZEN)` tries cheap
exact engines first. It hands over to the next engine only when a stage cannot decide within
its own bound.

1. **Bit-parallel pre-pass.** It runs only when the two circuits have at least 150 gates
   together. It can only claim `different`, and only with a replayed witness.
2. **`linear`.** It runs only when every gate has at most two qubits and the contract compares
   every output. Affine ANFs are canonical, so this stage decides either way.
3. **`zdd-native` with `order="auto"`.** It is bounded by 1,000,000 nodes and 0.25 s, and runs
   only for full-observation contracts. Exceeding a bound hands over.
4. **SAT.** `check_sat_equivalence` runs on whatever remains of the deadline.

The whole call shares one deadline. A decision that completes after it is `inconclusive`.
Invalid inputs raise before any budget is read. The result lists each stage with what it did
(`decided`, `handed_over` or `skipped`), why, and what it cost.

## What it claims

The outcome is that of an exact engine:
- the pre-pass and the ZDD stage give a replayed witness for a difference;
- `linear` and the ZDD stage give canonical equality for equivalence;
- SAT gives a replayed model or an UNSAT miter.

The policy changes the cost of a check, never its verdict.

## The frozen policy

`FROZEN` holds the parameters declared in the roadmap's 2026-11-30 protocol amendment, before
any measurement of this module. They are chosen from the M0 and R1 development records:
- the 150-gate threshold excludes the small cells on which R1's overhead failed;
- `order="auto"` removes the identity-order explosion of the Cuccaro variants.

The tests pin these parameters. Changing them to fit a measurement would invalidate the
confirmatory run.

## Measurement

`python -m benchmarks.escalation` measures five strategies, each under a 5 s budget per pair:
- `p1`, the policy itself;
- `p1_aa`, the same policy run again as the A/A arm;
- SAT alone;
- `zdd-native` alone in the identity order;
- `zdd-native` alone with `order="auto"`.

It reports each strategy's regret, that is, its time over the best strategy's on each pair.

The development run is informative. The decision is a single run on the frozen holdout of
`benchmarks/perf_families_manifest.json` (`--partition holdout --allow-holdout`). Its rule
has two parts:
- P1's maximum regret is strictly below each baseline's;
- its median regret is no higher than any baseline's.

**Measured once, rule not met.** The [2026-11-30 runs](../evidence/2026-11-30-escalation.md)
were one development run and the single holdout run. On the holdout, P1's maximum regret is
2.619, against at least 6,979 for every baseline. Its median regret is 1.392, above the 1.314
of `zdd-native` with `order="auto"`. The policy is therefore not recommended. Nothing here
changes a default or a public API.
