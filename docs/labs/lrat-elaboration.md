# Faster untrusted DRUP-to-LRAT elaboration

Research note for lot C1 of the 29 November 2026 performance roadmap. It changes only the
untrusted producer `symq.labs.lrat_export`; the checker `symq.labs.lrat_rup` is not modified.

## Trust boundary: unchanged

As in the [portable LRAT proofs](portable-phase-proofs.md) of #167, the SAT solver (Glucose 4
with DRUP logging) and the DRUP-to-LRAT elaborator are untrusted. Only `lrat_rup.check_lrat`,
the standard-library-only checker of addition-only positive-hint RUP LRAT, decides whether a
trace refutes the pinned formula. `prove_cnf` still returns `proof_checked` only after that
check, and the bundle consumers check again without a solver. A defect in the new elaborator
can therefore lose a proof (`proof_rejected`, `inconclusive`), but cannot make a satisfiable
formula pass.

## Two methods

`elaborate_drup(cnf, drup, method=..., trim=...)` and `prove_cnf(cnf, method=...)` take one of:

- **`watched`** (the default). The trace is replayed on a search database with two watched
  literals per clause and a persistent top-level (level-0) assignment, the unit-propagation
  closure of the active clauses. Checking a lemma pushes its negation as level 1, propagates,
  and backtracks. Conflict analysis keeps only the reasons the conflict depends on, listed in
  trail order and followed by the falsified clause: under the negated lemma each listed clause
  is then unit and none is satisfied, which is the order the kernel replays. When a lemma
  literal already holds at level 0, the reason of the *earliest* such literal on the trail is
  the conflict; a later one can depend on a literal the negated lemma falsifies, and the kernel
  would refuse that chain (a test keeps this case).
- **`scan`**, the previous algorithm, kept byte for byte: each step reruns full passes over a
  database that never shrinks, until a fixpoint, and keeps every unit it finds as a hint.

Deletion instructions are applied by `watched` to the search database only. The emitted trace
stays addition-only, so every hint still names a clause the kernel holds. A deletion of a
clause that justifies a level-0 literal, or is the level-0 conflict, is skipped, as drat-trim
does for unit deletions; those are counted as `kept_deletions`. If the solver deleted a clause
that a later lemma needs, the lemma is not RUP on the reduced database: every deleted clause is
then restored and the step retried (`fallbacks`), so `watched` accepts exactly the traces that
`scan` accepts. Both refuse a non-RUP addition (general RAT is unsupported), a malformed line,
an addition after the final empty clause and a trace that never derives it.

With `trim=True` (the default for `watched`) a backward pass keeps only the lemmas reachable
through hints from the final empty clause and renumbers them contiguously after the input
clauses, which [Lean's LRAT profile](lean-kernel-proofs.md) requires. `trim=False` emits every
lemma under its forward identifier. Trimming is not offered for `scan`.

This is forward elaboration followed by trimming. drat-trim's backward mode, which elaborates
only lemmas of the core and propagates core clauses first, is not implemented: it would also
skip the work spent on lemmas that trimming discards later.

## Limits

Every refusal raises `NonRupProof`, or `lrat_rup.InvalidProof` for syntax the kernel would
refuse, and every bound raises `lrat_rup.ProofLimit`; neither method returns a partial trace.
The meter counts the clauses visited in watch lists and the literals inspected, analysis,
trimming and rendering. Inside propagation the visits are accumulated and charged before the
next watch list once at least 4,096 have built up, and at the end of propagation. No visit is
left uncounted, but one charge can cover a whole watch list. The deadline and `max_visits`
checks can therefore run up to one watch list (at most the number of clauses) late. `max_bytes` bounds the emitted
(trimmed) text, and the integers held before trimming are bounded by `max_bytes` as well.

## Tests

`tests/test_lrat_elaboration.py`:

- byte identity of `scan` with a frozen copy of the previous elaborator
  (`tests/testkit/legacy_lrat_export.py`), on every trace below;
- the kernel accepts all three variants (`scan`, untrimmed and trimmed `watched`) on Glucose
  traces of pigeonhole formulas, random 3-SAT above the threshold filtered to UNSAT, and
  classical miters of equivalent Cuccaro-adder and random MCX pairs
  (`symq.labs.miter_cnf.export_classical_miter_cnf`); trimmed steps never exceed untrimmed
  steps, the trimmed trace is contiguous and every kept lemma is used;
- resolution refutations from the independent builder of `tests/test_lrat_rup.py`, with and
  without deletions of a parent of the next resolvent (which forces fallbacks);
- 400 random hostile traces on which both methods accept or refuse alike, with the same error;
- hand-written traces: redundant lemmas, an applied deletion that changes the hints, a lemma
  valid only before a deletion, kept deletions of level-0 reasons, a level-0 conflict, a lemma
  true at level 0, a non-RUP and a RAT-only lemma, an addition after the empty clause, an empty
  trace on a unit-contradictory formula;
- mutants (dropped hint, reversed reasons, missing conflict, hints not renumbered after
  trimming, identifier gaps) that the kernel, the Lean profile or the structural check refuse,
  and a mutated elaborator under which `prove_cnf` reports `proof_rejected`;
- exact visit boundaries, step, clause, byte and output-size limits, an expired deadline and an
  injected expiry inside propagation, all raising `ProofLimit`.

## Benchmark and recorded run

`benchmarks/lrat_elaboration.py` solves each declared formula once (pigeonhole, adder and
random MCX miters of growing size), then times every method on that same trace with repetitions
interleaved in a seeded order, checks each output with the kernel, and writes a JSON record with
the environment of `benchmarks/environment.py`, per-trial times, steps, bytes, visits and paired
ratios. A method that exceeds its limits on a case is recorded and not averaged in.

```bash
python -m benchmarks.lrat_elaboration --output lrat-elaboration.json --repetitions 15
python -m benchmarks.lrat_elaboration --output smoke.json --repetitions 1 --smoke
```

The roadmap's stop rule asks for a median reduction of elaboration time of at least 2x on the
miter corpus. A 15-repetition run on a quiet machine is recorded in the
[evidence page](../evidence/2026-11-30-lrat-elaboration.md), and the rule is met there. That
statement covers the measured development formulas on one machine; it is not a general speed
claim. `python -m benchmarks.lrat_elaboration --report <record>` reprints its summary and table.
