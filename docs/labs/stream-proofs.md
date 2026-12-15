# Portable LRAT proofs for the streaming Kraus SAT route

Research note for lot C2 of the 29 November 2026 performance roadmap. The new module
`symq.labs.stream_proof_bundle` is opt-in. [`verify_stream`](streaming-kraus.md) is not modified:
its defaults, its statuses and its `portable_certificate: False` stay as they are.

## The gap it closes

`verify_stream(backend="sat")` builds a hash-consed AND/XOR graph and sends each violation query
to one incremental Glucose instance, with the query as an assumption. A model is evaluated on
the graph and replayed on the scalar source before it becomes a refutation. An UNSAT answer, the
one that a positive verdict rests on, is recorded nowhere: the solver, its learned clauses and
the incremental assumption interface are all trusted.

The producer `export_stream_proof` runs the same execution and gives every query that reaches a
solver its own closed formula and a checked LRAT refutation. The consumer `check_stream_proof`
rebuilds everything and checks those refutations with the standalone kernel
[`lrat_rup`](portable-phase-proofs.md), without a SAT solver.

## One enumeration for both sides

Both sides call `anchored_stream._execute`, the function `verify_stream` calls, on the documents
frozen and hashed exactly as `verify_stream` freezes and hashes them, with its defaults (dead
slots collected, the minterm table, the Shannon domain). The graph they pass is a subclass of
`kraus_graph.Graph` that inherits node construction, simplification, anchoring and evaluation,
and replaces only the solver call:

- a query the graph reduces to the zero edge is **structural**: it needs no proof, and none is
  recorded;
- a query reduced to the one edge refutes as in `Graph.witness`;
- any other query becomes a closed CNF: the graph's nodes `1..|root|` in their Tseitin
  encoding, the unit clause of the true constant (node 1) and the unit clause of the query root.

The Tseitin templates are those of `phase_proof_bundle._encode_graph`, so the factored phase
proofs and these share one encoder (its AND and XOR clauses are the ones restated in
[Lean's gate contracts](lean-kernel-proofs.md); that is a statement about the model, not about
this Python). The prefix ends at the root because nodes only refer to earlier ones, so the
root's cone lies inside it. Why an UNSAT formula settles the query: for any assignment of the
graph inputs, giving every node its evaluated value satisfies every Tseitin clause and the unit
of the constant; so if the root were true on some input, the formula would be satisfiable. The
formula is closed (no assumption, no clause of an earlier query), which is what `prove_cnf`
requires.

Each query is labelled `(obligation, operation index, wire)` from the frozen source: one
`irreversible_record` per Z measurement or reset, then one `outputs` query per wire, then
`branch_phase`. The labels are descriptive; the graph checks each one against the operation
being executed, and a positive run must pose exactly as many queries as there are labels, so a
drift between the labels and `_execute` is an internal error, not a silent mislabel.

## What a positive verdict means

`check_stream_proof(source, contract, bundle, expected_source_sha256=..., expected_contract_sha256=...)`
returns `proved` only if all of the following hold:

1. the bundle has the closed schema below, with this module's kind, theorem
   (`anchored_stream_table_isometry_v1`) and encoder (`stream-dag-prefix-cnf-v1`);
2. the documents it is given hash to the two pins the caller supplied, and the bundle claims the
   same pins;
3. the rebuilt execution reaches `equivalent`, every query the rebuilt graph does not reduce to
   zero has exactly one entry, in query order, with its label, its byte-identical CNF and both
   digests, and `lrat_rup.check_lrat` verifies its trace against that CNF; no entry is left over;
4. the deadline still holds after the last check.

Under the trusted base below, this means that every UNSAT answer `verify_stream(backend="sat")`
relies on for these documents is a kernel-checked refutation of an explicit formula, and that
the remaining queries are zero by the graph's simplifications. The source theorem is the one of
[streaming Kraus obligations](streaming-kraus.md): final all-output equality and an
input-independent branch phase, after deterministic event elimination, for the declared XOR-table
isometry contract.

A bundle is not self-authenticating. The pins must come from documents the consumer trusts
(`describe_stream_obligation` computes them from the documents, with no solver), never from the
bundle. A correct proof of an unrelated contradiction, a bundle of another source, and a
bundle relabelled with another source's pins are all refused (tested).

## Trust boundary

| Removed from the trusted base of a positive verdict | Still trusted |
| --- | --- |
| Glucose, in `verify_stream`'s incremental instance and in the fresh proof-logging one | the documents and the pins the consumer supplies |
| the incremental assumption interface and learned clauses | the snapshot, validation and hashing of `anchored_kraus` |
| PySAT's DRUP log and the DRUP-to-LRAT elaborator of `lrat_export` | the streaming reduction in `_execute` (prefix-information lemma, anchoring, output and phase obligations, domain and table construction) |
| the watchdog timer and interrupt | the graph's hash-consing, constant folding and XOR cancellation, which decide every structural query |
| | the prefix selection and the Tseitin templates |
| | the `lrat_rup` kernel, Python and the hardware |

None of the still-trusted parts is machine-verified. Structural queries in particular carry no
proof object: on the independent cohort, many positive cases have no solver query at all, and
their `proved` verdict rests entirely on the rebuilt graph. The result says how many queries
were structural and how many were proved.

## What is not proved

- A refutation (`not_proved`) carries the same kind of evidence as in `verify_stream`: a model,
  evaluated on the graph and replayed on the scalar source. It is the first refuted query, which
  is the same one as in `verify_stream` because each query's satisfiability does not depend on
  the solver; the witness itself may differ.
- Nothing about the ANF backend, generic channels or observed instruments (see
  [streaming Kraus obligations](streaming-kraus.md)).
- No formal verification of the reduction, the encoder or the kernel; no performance claim.

## Interface and statuses

- `describe_stream_obligation(source, contract)`: `ready` with `source_sha256` and
  `contract_sha256`, the values `verify_stream` reports; `proved` is always `False`.
- `export_stream_proof(source, contract, *, budget, limits, max_terms, max_seconds, ...)`:
  `proved` with a `bundle` (only after `check_stream_proof` accepted it on the detached
  documents), `not_proved` with `obligation` and `witness`, `inconclusive` (`obligation` is
  `resources`, or `proof` with `query`, `query_obligation` and `prover_status` when a solver query
  did not reach `proof_checked`, for example `proof_rejected` for a trace outside the RUP subset),
  `invalid` (the producer's own bundle was refused), or `unsupported` (no python-sat, or an
  address or target wider than `anchored_kraus` supports). A fully structural positive needs no
  solver.
- `check_stream_proof(...)`: `proved`, `invalid`, `inconclusive` or `unsupported`; a positive
  reports `proved_queries`, `structural_queries`, `queries` and `checked_steps`.

On a positive, `independent_unsat_checked` means that every query the graph does not reduce to
zero has a kernel-checked refutation; it holds vacuously when `proved_queries` is 0, so read the
two together.

Malformed documents raise `ValueError`, as in `verify_stream`; so does a malformed pin. The
bundle is JSON data: `kind`, `schema_version` (1), `theorem`, `encoder`, `source_sha256`,
`contract_sha256` and `proofs`, a list of entries with exactly `query`, `obligation`,
`operation_index`, `wire`, `cnf_sha256`, `lrat_sha256`, `cnf` and `lrat`.

## Resources

All work shares one deadline (`max_seconds`, intersected with `budget` and any active
`VerificationSession`, never restarted); node and byte session caps are refused, as in
`verify_stream`. `limits` (`lrat_rup.Limits`) bound each proof, its check, and the total text
of the bundle. `max_terms` caps the literal tokens of each query's CNF; in `verify_stream` it
caps the clauses of its one incremental solver, so the two are not the same bound.
`max_graph_nodes`, `max_operations` and `max_json_items` are `verify_stream`'s. These are
explicit-data limits, not an OS memory guarantee.

## Measuring the overhead

`benchmarks/stream_proofs.py` times `verify_stream(backend="sat")`, `export_stream_proof` and
`check_stream_proof` on the first 40 programs of the independent loader cohort
(`tests/testkit/kraus_loader_cases.py`, seed 16400) and on `dense_case(n)` for n = 8, 16, 32,
equivalent and mutant. It interleaves the methods in a seeded order (15 repetitions by
default), records the machine and software with `benchmarks.environment`, and reports paired
ratios to `verify_stream`, proof sizes, structural and proved queries, and every obligation the
producer could not prove. It fails if `export` and `verify_stream` disagree. The roadmap sets no
stop rule for this lot, and none of these synthetic development cases is a holdout.

```bash
python -m pytest -q tests/test_stream_proof_bundle.py
python -m benchmarks.stream_proofs --output stream-proofs.json
python -m benchmarks.stream_proofs --report stream-proofs.json
```

The export does strictly more work than `verify_stream`: a fresh solver per query, proof
logging, elaboration, two kernel checks and a full rebuild by the consumer. Its cost is the
price of a smaller trusted base, not an optimization.

**Measured once.** The [2026-11-30 run](../evidence/2026-11-30-stream-proofs.md) of these 46
cases, 15 repetitions, found every verdict in agreement. Exporting cost a per-case median of
1.87–6.37x `verify_stream` on the proved cases, and checking 0.841–1.74x. Every median call
took under 11 ms. These are small synthetic cases; no performance claim follows.
