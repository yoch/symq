# Bit-parallel refutation before a complete engine

Research module `symq.labs.bit_parallel` (no API promise), lot R1 of the
[performance roadmap of 29 Nov 2026](https://github.com/yoch/symq/pull/302).

## What it does

A wire holds one Python integer whose bit `i` is the wire's value in lane `i`. One pass over
the gate list then evaluates every lane:

- `X` flips the whole word;
- `CX` XORs in its control's word;
- `MCX` XORs in the AND of its control words.

`refute(left, right, contract)` simulates both circuits on the same lanes and looks for a lane
where they differ under a `symq.sat.Contract`:

- contract constants are forced in every lane;
- lanes violating the assumption are discarded, the assumption being evaluated bit-parallel
  with the grammar of `symq.sat.assumptions`;
- observed outputs, `output_map` and restored wires are compared as the SAT miter compares
  them.

Lane schedule:

- **First round:** up to half of it is deterministic: all-zero, all-one, every input of
  Hamming weight 1 and `w-1`, then weight-2 pairs and their complements. These lanes are built
  directly in transposed form.
- **Remaining lanes:** come from a generator seeded by `(seed, round)`.

`refute_then_sat` and `refute_then_check` run the pre-pass first. If it finds nothing, they
hand the pair to `check_sat_equivalence` or `check_equivalence` under the *same* absolute
deadline.

## What it claims

Only `different`. A differing lane becomes an input assignment, which is replayed through the
same concrete check as a SAT model: the contract constants, the assumption (`evaluate`), and
`Circuit.run` on both circuits for the observed and restored wires. A lane that differs
without a confirming replay raises `InternalInconsistency`.

`no_difference_found` proves nothing. A difference confined to very few inputs can be missed,
for example an inserted MCX whose controls must take a specific mixed pattern. Such a pair is
then decided by the complete engine, never by the pre-pass.

## Tests

`tests/test_bit_parallel.py`:

- **Lane-by-lane differential** against `Circuit.run` on random circuits.
- **Exhaustive lanes** reproduce the `truthtable` backend bit for bit.
- **Bit-parallel assumption masks** match scalar `evaluate`.
- **Transposed structured lanes** match a lane-by-lane construction.
- **Exhaustive cross-check:** with every input as a lane, the pre-pass finds a difference
  exactly when an exhaustive contract-aware comparison does.
- **Contracts:** random constants, observed subsets, restored wires and assumptions.
- **Mutations and boundaries:**
  - a substituted simulator that invents a difference is rejected by the replay;
  - a rare-difference mutant is missed and reported as `no_difference_found`;
  - a wide MCX inserted first is caught by the all-one lane.
- **Composite checks** agree with `check_sat_equivalence` and `check_equivalence`.
- **Deadlines:** they are shared, and a deadline reached in the pre-pass gives `inconclusive`
  through the SAT composite.

## Measurement

`python -m benchmarks.refutation_prepass` runs each engine alone and with the pre-pass, on the
development pairs of `benchmarks.perf_families`, in paired, order-randomized repetitions. Every
decisive verdict is checked against its frozen label. The script applies the roadmap's
predeclared stop rule, per engine. The recorded run and its decision are in the
[evidence page of lot R1](../evidence/2026-11-29-refutation-prepass.md): the stop rule
rejects adoption for both engines. Nothing here changes a default or a public API.
