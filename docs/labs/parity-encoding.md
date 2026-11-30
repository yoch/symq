# Parity-form miter encoding (research, roadmap lot S4)

`symq.labs.parity_encoding` is an opt-in alternative encoder for the classical SAT miter. It
answers the same question as `symq.sat.check_sat_equivalence`, under the same `Contract`, with
the same three outcomes. It changes only how the CNF is built. No default, engine choice, proof
path or stable API uses it.

**Status.** Implemented, tested and measured once. The predeclared 15-repetition development run
is recorded on the [evidence page of 30 November 2026](../evidence/2026-11-30-parity-encoding.md):
**the stop rule is not met.** Both policies have a geometric-mean gain of about 3.57x, but one
sub-millisecond case is slower than the declared bound. The holdout is therefore not timed.

## What it builds

Each wire holds a *parity form*: a constant bit and a mask over base literals,
`wire = c XOR (XOR of the base literals in the mask)`. The mask is a Python `int`.

- **Base literals.** These are the shared input variables, plus one Tseitin AND variable per
  distinct conjunction. Both circuits of the miter are encoded in this one variable space, through
  the same tables.
- **X and CX.** `X` toggles the constant. `CX` XORs the control's form into the target's form. No
  variable or clause is emitted.
- **CCX and MCX.** The control forms are simplified first:
  - a constant-zero control makes the gate a no-op;
  - constant-one controls drop out;
  - a repeated form is kept once;
  - a form together with its complement makes the gate a no-op.

  Zero remaining controls is an `X`; one is a `CX` from that form. Two or more are each
  materialized as one literal. Their sorted tuple is hashed, and its first occurrence gets one
  fresh variable `a` with the `k + 1` clauses of `a <-> AND(literals)`. The bit of `a` is then
  XORed into the target's mask.
- **Materialization.** A mask becomes one positive literal through a table keyed by the mask
  itself; the constant becomes the literal's polarity. A one-bit mask is its base literal.
  Otherwise the `policy` argument decides:
  - `whole`: a left-to-right XOR chain over the mask's bits in ascending base order. Every prefix
    of the chain is registered under its own mask.
  - `nearest`: take the registered mask `B` closest to `A` among the 128 most recent
    (`NEAREST_WINDOW`, fixed before any measurement), provided `|A xor B| < |A|`. Then
    `A = B xor (A xor B)` costs one XOR node plus the materialization of the difference. Without
    such a `B`, the `whole` chain is used.

  Each XOR node is one variable and four clauses. No native XOR constraint is emitted.
- **Outputs.** An observed pair is compared as the single form `L xor R`. If its mask is empty,
  the difference is a constant. A zero constant needs no clause. A one constant makes the pair
  differ on every legal input, and the forced-true literal stands for it. Otherwise the difference
  mask is materialized once. A restored wire is compared with its own initial form, on each side.
- **Contract.** `input_constants` are folded into the initial forms. The input variable keeps
  its unit clause, so that a model still carries the witness bit. The `assumption` is encoded
  over the input variables by `symq.sat.assumptions.tseitin`, as in the default miter.

The miter clause is the disjunction of the difference literals. When every difference is the
constant zero, the miter clause is `NOT true` instead. Either way the closed formula goes to the
solver, and `equivalent` comes only from its UNSAT.

Every variable is defined by a biconditional, so each input assignment has exactly one extension
satisfying the definitions. By induction over the gates, each form equals its wire's value in
that extension. The formula is therefore satisfiable exactly when the contract admits a
counterexample. Every model is still replayed by `symq.sat.miter._checked_model`. A model that
is not a counterexample raises `InternalInconsistency`.

```python
from symq import Circuit
from symq.labs.parity_encoding import check_parity_equivalence, parity_miter_size

# AND(x0, x0 XOR x1) and AND(x0, NOT x1) are different conjunctions with equal values.
left = Circuit(3).cx(0, 1).ccx(0, 1, 2)
right = Circuit(3).x(1).ccx(0, 1, 2).x(1).cx(0, 1)
assert check_parity_equivalence(left, right, policy="nearest").outcome == "equivalent"

# A pure X/CX pair with equal outputs: no AND, no XOR node, every difference is constant.
linear = Circuit(4).cx(0, 1).cx(2, 1).x(3)
size = parity_miter_size(linear, Circuit(4).x(3).cx(2, 1).cx(0, 1))
assert size["and_variables"] == size["xor_variables"] == size["difference_literals"] == 0
```

## How it differs from the archived XAG pilot

The pilot is PR #75, archived by #76. Its report is `research/symq-v2/XAG.md` at commit
`d18e0183`, and its prototype is at commit `cb1bf8a6`. It was negative: a geometric mean
SSA/XAG of 0.839 on ten cases, with the CNF growing by 60–130 % on dense random circuits.

| | Pilot (#75) | This module |
| --- | --- | --- |
| Variable space | One range per circuit; inputs tied by equivalence clauses | One space; both circuits read the same input variables |
| AND sharing across sides | None | Same table: an identical conjunction on both sides is one variable |
| Duplicate AND search | Linear scan over all AND nodes | Dictionary on the sorted literal tuple |
| XOR chain cache | `(min, max)` literal pairs | The whole `int` mask, every chain prefix included |
| Output comparison | Each side's form materialized, then XORed | One difference mask: empty means a constant (no clause), else one materialization |
| Materialization | Always left to right | `whole`, or `nearest` (reuse a registered form) |
| MCX | Chain of binary ANDs in gate order | One k-ary AND over sorted, simplified control literals |
| `input_constants` | Unit clauses only | Folded into the initial forms, unit clauses kept for the witness |
| `assumption` | Not encoded by the pilot's miter | Encoded as in the default miter |

What is **not** new:

- **Lazy materialization.** The pilot already emitted a parity chain only when a form was
  compared. It also emitted an AND definition only when a compared form reached it. This module
  is less lazy there: an AND is defined when its gate is encoded, as in the default encoder.
- **Native XOR constraints.** There are none, as in the pilot: Glucose sees ordinary clauses. A
  solver with Gauss–Jordan elimination (CryptoMiniSat) is not used. No dependency was added.

Some choices also differ from the default encoder, besides the parity forms: the k-ary
conjunctions, the sorted and simplified controls, and the folded constants. A measured
difference therefore cannot be attributed to the parity forms alone. Lot S2 measured those local
canonicalizations separately (draft PR #306).

## Tests

`tests/test_parity_encoding.py` (marker `sat`) covers the following.

- **Differential sweep.** There are 300 seeded pairs of widths 2–10 with X, CX, CCX and MCX
  gates (up to six controls). The right side is one of:
  - an equivalent variant (commuting swaps, cancelling pairs);
  - a *semantic* variant, whose rewritten conjunctions make the two sides' forms differ;
  - a clean-ancilla V-chain;
  - a mutant;
  - an independent circuit.

  The contracts cover constants, observed outputs, restored wires, output maps and assumptions.
  Both policies must agree with exhaustive `Circuit.run` and with `check_sat_equivalence`, and
  every witness is replayed again by the test.
- **CNF facts.**
  - A pure X/CX pair has no AND variable. When its outputs are equal it has no XOR variable either,
    and the closed formula is just `T` and `NOT T`.
  - Syntactically equal outputs give constant differences.
  - Permuted controls share one AND across the two sides.
  - Folded constants make inert gates emit nothing.
  - Repeated and complementary controls are folded.
  - `nearest` reuses a registered form, and its scan is bounded by the window.
- **Multipliers.** Tower multipliers agree with the schoolbook and Karatsuba multipliers (GF(16),
  GF(64)), and so do their target-flip mutants. The public KMB GF(16) pairs agree as well (marker
  `corpus_bilinear`).
- **Mutation tests.** Nine broken encoders must each be caught by the same sweep, through a wrong
  verdict or an unreplayable model:
  - a CX that ORs masks;
  - a CX that drops the constant;
  - an AND missing either kind of clause;
  - an XOR node missing a clause;
  - inverted literal polarity;
  - wrongly folded constants;
  - `nearest` subtracting instead of XORing;
  - `nearest` using a neighbouring base.
- **Resource guards.** These run on an injected clock with a stand-in solver:
  - a deadline before the first gate, within the gate loop (at most one poll interval late),
    inside one long materialization, while differences are built, during chunked loading, or
    during the solve is `inconclusive`, never a verdict;
  - invalid inputs raise whatever the budget;
  - without a deadline the formula is loaded in one piece.

## Measurement protocol

`python -m benchmarks.parity_encoding` measures the protocol of the 2026-11-30 amendment of the
[performance roadmap](https://github.com/yoch/symq/pull/302):

- **Cases.** The 36 development pairs of `benchmarks/perf_families_manifest.json`, and the 9
  classical comparative development cases.
- **Arms.** `default` (`check_sat_equivalence`), `default_aa` (the same call again),
  `parity_whole` and `parity_nearest`.
- **Schedule.** 15 interleaved repetitions with a fixed seed, and 5 s per trial.

The harness records the CNF size and peak Python allocation of each arm, every trial's outcome
and time, the machine and the code receipt. It cannot read the holdout.

`decision()` applies the rule to each parity arm. The geometric mean over cases of
`median(default) / median(arm)` must be at least 1.2. No case may be slower, where slower means
a ratio `arm / default` above both 1.10 and the worst A/A case ratio of the same run. A holdout
run follows only if the development run meets the rule. `--report PATH` prints the tables and
the decision of a recorded run; a run with fewer repetitions or cases is labelled a smoke run.

```bash
python -m benchmarks.parity_encoding --output parity.json
python -m benchmarks.parity_encoding --report parity.json
```

## Limitations

- **The encoder is pure Python.** Its cost is part of every measured time.
- **No proof export.** The parity CNF has no `miter_cnf` snapshot and no LRAT path. Its k-ary
  ANDs are outside the binary AND/XOR clauses that `formal/symq_runtime/GateCNF.lean` models.
- **No cone pruning.** An AND whose bit cancels out, or never reaches an output, keeps its
  definition clauses.
- **`nearest` sees only part of the table.** It scans a fixed window, not every registered form.
