# Non-interruptible SAT solvers in a killable worker (research)

`symq.labs.isolated_decide.decide_isolated` decides the classical SAT miter with a solver that
cannot be interrupted, CaDiCaL 1.9.5, or with Glucose 4, inside a separate Linux process that
the parent kills at the wall deadline. It is lot S3 of the performance roadmap of
29 November 2026 (`docs/plans/2026-11-29-performance-roadmap.md`, reviewed in its own pull
request). It is opt-in research code: nothing in SymQ calls it. `check_sat_equivalence`, its
solver list (`symq.sat.encoding._INTERRUPTIBLE` still excludes CaDiCaL, on purpose), every
default and every engine choice are unchanged. No new dependency: both solvers ship with
`python-sat`.

## Scope

- **Question.** The classical miter of `check_sat_equivalence`, under a `Contract` with
  `input_constants`, `observed_outputs`, `restored_wires` and `output_map`. An `assumption` is
  refused (`ValueError`): it is not part of the exported formula.
- **Formula.** The closed CNF of `symq.labs.miter_cnf.export_classical_miter_cnf`, with its
  bounded encoder. It is the `build_miter` encoding with duplicate literals and tautological
  clauses removed. It is equisatisfiable with the in-process clause list but not identical to
  it, so even Glucose can search differently in the worker.
- **Solvers.** `"glucose4"` and `"cadical195"`, an exact allowlist; any other name is refused
  before anything runs, and the worker refuses a request naming another one.
- **Platform.** Linux only (process groups, `waitid(WNOWAIT)`, `RLIMIT_AS`). Elsewhere, and
  under an inherited node or term budget, the result is `unsupported`.
- **Refusals.** Invalid circuits, a contract that observes nothing, widths that differ and
  out-of-range limits raise, as they do in `check_sat_equivalence`.

## How a call runs

1. The parent snapshots and validates the circuits and the contract, then exports the CNF under
   the call's deadline and caps (variables, clauses, bytes).
2. It writes a canonical JSON request with a closed schema: kind, schema version, solver,
   proof flag, DIMACS text, a conflict budget and an output cap. No path, module name,
   executable or Python object comes from the request. A request above `max_request_bytes` is
   refused before any process is started.
3. It starts `python -I -c <bootstrap>`. The fixed bootstrap sets `RLIMIT_AS`, `RLIMIT_CPU`
   and `RLIMIT_CORE` before it reads the worker. The worker is `_isolated_decide_worker.py`,
   the file shipped next to the module, run by its path. It imports only the standard
   library and `pysat`, never SymQ, so the child does not depend on which `symq` the isolated
   interpreter would find first, and its start-up does not pay for importing SymQ.
4. `isolated_miter_supervisor._run_capped` supervises it: bounded stdout and stderr, the wall
   deadline, `SIGKILL` of the whole process group, reaping, and a refusal of any result when the
   cleanup cannot be confirmed.
5. The child builds `Solver(name=..., bootstrap_with=clauses, with_proof=...)`, calls `solve()`,
   or `solve_limited()` after `conf_budget` when a conflict budget is given. It prints one
   canonical frame: `sat` with a model, `unsat` with a DRUP trace if one was requested,
   `unknown`, or `error` with a fixed code.
6. The parent accepts only a canonical frame of the closed schema for its status, from a worker
   that exited with status 0.

## Trust boundary

| Result | What it rests on |
| --- | --- |
| `different` | The model is replayed by `symq.sat.miter._checked_model`: `Circuit.run` on both circuits, the observed outputs, the restored wires and the input constants. The solver and the worker are not trusted. |
| `equivalent`, `proof_status="proof_checked"` | The DRUP trace is elaborated by `symq.labs.lrat_export.elaborate_drup` (untrusted) and accepted by `symq.labs.lrat_rup.check_lrat`, in the parent, within the remaining deadline, against the parent's own CNF and its SHA-256. The Python source-to-CNF encoding stays trusted, as in every SAT result of SymQ. |
| `equivalent`, `proof_status="solver_trusted"` | The solver's UNSAT and the worker transport. The detail reads `UNSAT (solver-trusted, isolated cadical195)`. |

The `solver_trusted` row is the trust boundary. Without a proof the parent can check nothing
in an UNSAT frame, so a forged `unsat` frame is believed and labelled solver-trusted, exactly
as an in-process solver UNSAT is. Passing `want_proof=True` closes this gap: then only a
checked proof gives `equivalent`, and an UNSAT without a proof, or with a proof the
elaborator or the kernel refuses, is `inconclusive`.

A well-formed model that is not a counterexample raises `InternalInconsistency`, as in
`check_sat_equivalence`. The parent cannot tell a forged model from an encoding bug, and
neither is a verdict. A malformed frame never gives a verdict.

The threat model is untrusted data and solver output, not hostile code. The worker runs as the
same user, with the same interpreter and files, so it is not a sandbox. `RLIMIT_AS` bounds
virtual address space, not RSS. The CNF export and the proof check run in the parent and only
poll the deadline; only the worker is OS-limited.

## Results that are not decisions

`inconclusive` carries a short `reason`:

- `deadline`: the wall deadline passed while exporting, solving, replaying or checking. A
  decision completed after the deadline is not returned.
- `encoding_limit`: the bounded exporter's caps were reached.
- `request_limit`: the request is larger than `max_request_bytes`; no worker was started.
- `output_limit`: the worker's stdout or stderr exceeded `max_output_bytes`.
- `worker_failed`: the worker exited with a nonzero status, was killed (for example by its
  memory or CPU limit), or could not start.
- `worker_error`: the worker reported an error frame (refused request, memory, solver failure,
  output cap).
- `malformed_frame`: the output is not one canonical frame of the closed schema.
- `solver_unknown`: no answer within `max_conflicts`.
- `proof_missing`, `proof_refused`, `proof_limit`: a requested proof was absent, rejected by the
  elaborator or the kernel, or ran out of its `lrat_rup.Limits`.

On this base the elaborator is the one before lot C1. It is quadratic, and it exhausts its
default visit limit on traces of a few thousand lines (for example `gf2n-impl-n4-equiv`, or
`kmb-gf16-original-vs-tower`). In practice `proof_checked` is reachable only on small instances
here. The benchmark below measures solver-trusted UNSAT only.

## Tests

`tests/test_isolated_decide.py`:

- Differential: 28 seeded random pairs per solver, with random contracts using every supported
  field. Both solvers agree with `check_sat_equivalence` and with exhaustive execution on every
  input the contract allows. Every `different` witness is one of the inputs on which execution
  differs.
- Proofs: with `want_proof=True`, CaDiCaL and Glucose traces reach `proof_checked`, including a
  clean-ancilla contract. A real trace delivered through a forged frame is accepted. The same
  trace emptied, reduced to its deletions, with a flipped literal, a non-integer token, a
  foreign variable or a missing terminator is refused, as are forged `unsat` frames with a
  bad proof for a pair that differs. An elaborator mutant and two kernel mutants show the
  kernel is the only authority.
- Forged frames: a model that does not replay, or that violates the input constants, raises
  `InternalInconsistency`. A real counterexample from a forged frame is accepted, because it
  replays. An unproved `unsat` frame is only solver-trusted, even on a pair that differs, and is
  refused once a proof is requested. Twenty-five malformed frames are each refused. A
  valid-looking frame from a worker that exits with a nonzero status is refused.
- Isolation: a sleeping worker with a grandchild is killed at the deadline (`timing`
  marker). A stdout flood is capped. A memory hog fails, both under its own limit and under
  the real bootstrap's `RLIMIT_AS`. An oversized request or CNF starts no worker. Solver names
  outside the allowlist are refused by the parent, by the request builder and by the worker
  itself. Other platforms, inherited budgets and expired sessions give no verdict. Decisions
  reached after the deadline are `inconclusive`.
- Protocol: the request schema is closed and canonical, the worker's DIMACS parser is strict,
  and the bootstrap sets the limits before it runs the fixed worker file.

`tests/test_isolated_solvers_bench.py` checks the decision rule of the harness on synthetic
records.

## Measurement, and no claim

```bash
python -m benchmarks.isolated_solvers --list
python -m benchmarks.isolated_solvers --output isolated-solvers.json
python -m benchmarks.isolated_solvers --report isolated-solvers.json
```

The harness runs the eight solve-dominated development cells frozen by the protocol amendment
of 30 November 2026. It uses four arms: in-process Glucose (`check_sat_equivalence`), the same
call again as an A/A arm, isolated Glucose and isolated CaDiCaL. Each trial has a 5 s budget.
There are 15 repetitions after one untimed warm-up, and each repetition shuffles the cells and
the arms with a fixed seed.

An isolated trial includes the CNF export, the worker start-up, clause loading in the child,
the search and the replay. The record keeps these stages and the solve time the child reports,
so the overhead of the conversion and the process is visible. An undecided trial counts at the
budget; the amendment fixes this convention for P1 and is silent for S3.
`decision(record)` applies the amended rule:

- the median, over the eight cells, of isolated CaDiCaL's paired ratio to in-process Glucose
  is at most 0.80;
- no cell is slower, where a cell is slower only if its ratio exceeds both 1.10 and the worst
  A/A cell ratio of the same run.

The rule is read only on a complete run.

**Measured once, rule not met.** The 15-repetition run on a quiet machine is recorded on the
[evidence page of 30 November 2026](../evidence/2026-11-30-isolated-solvers.md). The median
cell ratio of isolated CaDiCaL to in-process Glucose is 1.431, and five of the eight cells are
slower. The worker's start-up and transport cost 48 to 56 ms per call. The roadmap reads this
as a negative result; whether to keep the module is the maintainer's decision.
