# Local canonicalization of the SAT miter (opt-in research options)

`symq.labs.canonical_encoding` builds the classical shared-input SAT miter of
`symq.sat.check_sat_equivalence` with three independently switchable local
normalizations, so that each can be measured on its own. It is lot S2 of the
performance roadmap of 29 November 2026 (`docs/plans/2026-11-29-performance-roadmap.md`,
reviewed in its own pull request). **The default
encoding is unchanged**: `symq.sat`, `build_miter`, the CNF exported and hashed by
`symq.labs.miter_cnf` and the proof bundles, and every engine choice are untouched.
Nothing selects these options automatically.

## Scope

The theorem, the contract (`input_constants`, `observed_outputs`, `restored_wires`,
`output_map`, `assumption`) and the three outcomes are exactly those of
`check_sat_equivalence`. Only the CNF differs, and it is satisfiable exactly when
the declared miter has a counterexample. A `different` verdict carries a witness
replayed by the same `_checked_model` as the default path (`Circuit.run`, the
constants and the assumption); a model that is not a real counterexample raises
`InternalInconsistency`. An `equivalent` verdict is a solver UNSAT relative to the
stated encoding, with no proof trace. A deadline is polled every 64 gates and
between clause chunks, and any expiry is `inconclusive`.

`formal/symq_runtime/GateCNF.lean` models only the binary AND/XOR clauses of the
default encoding. The k-ary AND of option (c) is outside that model, and none of
these options is used by a proof export.

## The options

`EncoderOptions(fold_constants, sort_controls, kary_and)`; all off reproduces the
default `build_miter` clause for clause.

- **(a) `fold_constants`.** A wire named in `input_constants` starts the gate
  loop as the true or false literal instead of its input variable. The input
  variable is still allocated with its unit clause, so the model still carries
  the witness bit, and the assumption is still stated over the input variables. A
  restored wire is compared with the literal it started from, which the unit
  clause makes equal to its input variable. A gate controlled by a constant-zero
  wire then costs nothing, and a Toffoli writing into a clean ancilla makes the
  ancilla hold the AND itself.
- **(b) `sort_controls`.** Before the AND is built, the control literals are put
  in a canonical form: true literals and repeats dropped, a false literal or a
  complementary pair giving false, and three or more remaining literals sorted by
  variable. Gates whose controls are permutations of each other then share their
  AND chain. Two literals keep their order, since a binary AND is already hashed
  on the unordered pair. Without folding no wire literal is ever constant,
  repeated or complemented on another wire (each prefix of a reversible circuit
  is a bijection), so only gates of three controls or more get a different
  encoding; the CNF of a circuit of X, CX and CCX gates is the default one.
- **(c) `kary_and`.** A conjunction of `k >= 3` distinct literals gets one fresh
  variable and `k + 1` clauses, hashed on the sorted literal tuple, instead of a
  chain of `k - 1` binary ANDs (`k - 1` variables, `3(k - 1)` clauses). The chain
  shares common prefixes between gates and the k-ary node does not, so the
  outcome is genuinely uncertain: on a clean-ancilla MCX ladder, folding alone
  gives a smaller CNF than folding with the k-ary AND.

## Tests

`tests/test_canonical_encoding.py`:

- 180 seeded random pairs (widths 2 to 10, X/CX/CCX/MCX with up to six
  controls; sound variants by commutation and cancellation, permuted controls,
  gates guarded by a constant-zero wire, negated-control expansions, mutants and
  unrelated circuits) under random contracts using every field. For each, all
  eight combinations give the verdict of the default `check_sat_equivalence`,
  and both agree with exhaustive execution on every input the contract allows.
  Every `different` witness is replayed independently.
- The all-off combination emits the default clauses exactly; (b) and (c) change
  nothing on circuits without a gate of three controls.
- Exact clause and variable counts of each option, and an exhaustive check that
  the k-ary clauses define `out <-> AND(controls)`.
- Mutation tests: a k-ary AND missing its long clause or one short clause, a
  k-ary hash that ignores polarity, folding with the wrong polarity, and a sort
  that drops a control are each caught, both by a targeted case and by the
  random differential corpus alone.
- Resource guards on an injected clock: an expired deadline stops before the
  first gate and at most 64 gates after it, a late solver answer is never a
  verdict, clause loading stops at the deadline, invalid inputs raise whatever
  the budget.

## Measurement, and no claim

```bash
python -m benchmarks.encoder_options --list
python -m benchmarks.encoder_options --output encoder-options.json
```

The harness runs nine arms per case (the eight combinations and the unmodified
`check_sat_equivalence`) with 15 paired, interleaved repetitions in a seeded
random order. It records CNF variables and clauses, encode, solve, replay and
total seconds, an untimed peak Python allocation, the environment and the source
receipt. Its cases are generated families (adders, MCX cascades, random MCX lists
with permuted controls, clean-ancilla ladders, GF(2^n) multipliers), the `dev`
split of the QCEC corpus and the classical development cases of the comparative
manifest. No holdout or extension circuit is read. Cases that some arm cannot
decide within seconds (GF(2^8) multipliers, the two largest random MCX lists) are
declared slow and run only with `--include-slow`; an undecided trial is recorded
as `inconclusive` and enters no ratio.

**No performance claim is made.** The plan's stop rule is a median end-to-end gain of at
least 20 % with no instance more than 10 % slower. A 15-repetition run on a quiet machine is
recorded in the [evidence page](../evidence/2026-11-29-encoder-options.md): no switch
combination meets that rule. Gains are large but confined to the shapes each switch targets,
and slowdowns appear where the CNF barely changes. Any change of default would be a separate
maintainer decision.
This work touches the same encoding as the in-encoding caps of
[#193](https://github.com/yoch/symq/issues/193), which it does not change.
