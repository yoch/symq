"""Opt-in parity-form miter encoder over one shared variable space (research, roadmap lot S4).

The default miter (:mod:`symq.sat.miter`) gives every CX its own Tseitin XOR variable. This
module keeps every wire as a *parity form* instead, and only emits clauses where a nonlinear
gate reads a wire or where an output pair is compared:

    wire = constant XOR (XOR of the base literals in its mask)

* **Base literals** are the shared input variables (base index ``w`` for wire ``w``) and one
  Tseitin AND variable per distinct conjunction (base indices ``width``, ``width + 1``, ...).
  A mask is a Python ``int`` whose bit ``i`` stands for base literal ``i``.
* ``X`` toggles the constant and ``CX`` XORs the control's form into the target's form. Neither
  emits a clause or a variable.
* A CCX/MCX first simplifies its control *forms*: a constant-zero control makes the gate a
  no-op, constant-one controls drop out, a repeated form is kept once and a form next to its
  complement makes the gate a no-op. Zero remaining controls is an ``X``, one is a ``CX`` from
  that form. Two or more are *materialized* (below) as one literal each, and their sorted tuple
  is hashed: its first occurrence gets one fresh variable ``a`` with the ``k + 1`` clauses of
  ``a <-> AND(literals)``. ``a`` becomes a new base literal, and its bit is XORed into the
  target's mask.
* **Materialization** turns a mask into one positive literal through a table keyed by the mask
  itself (the constant becomes the literal's polarity). A one-bit mask is its base literal.
  Otherwise, per ``policy``:

  - ``whole``: a left-to-right XOR chain over the mask's bits in ascending base order; every
    prefix of the chain is registered under its own mask, so a later mask with the same low
    bits reuses it;
  - ``nearest``: reuse the registered mask ``B`` that minimizes ``|A xor B|`` among the
    ``NEAREST_WINDOW`` most recently registered ones, provided ``|A xor B| < |A|``; then
    ``A = B xor (A xor B)`` costs one XOR node plus the (recursive) materialization of the
    difference. Without such a ``B`` the ``whole`` chain is used.

  Each XOR node is one fresh variable and four clauses; both inputs are positive literals.
* **Outputs.** The difference of an observed pair is the single form ``L xor R``: its mask is
  ``mask_L xor mask_R`` and its constant ``c_L xor c_R``. An empty mask is a constant: zero
  needs no clause, one makes the pair differ on every legal input (the forced-true literal
  stands for it). Otherwise the difference mask is materialized once. A restored wire is
  compared with its own initial form, on each side, the same way.
* **Contract.** ``input_constants`` are folded into the initial forms: the wire starts as the
  constant, and its input variable is kept, with its unit clause, only so that a model carries
  the witness bit. The ``assumption`` is encoded over the input variables by
  :func:`symq.sat.assumptions.tseitin`, as in the default miter.

The miter clause is the disjunction of the difference literals; when every difference is the
constant zero it is the negation of the forced-true literal, so the closed formula is still
handed to the solver and an ``equivalent`` verdict still comes only from its UNSAT.

**Exactness.** Every variable is defined by a biconditional: an XOR node by its four clauses, an
AND by its ``k + 1``. For each assignment of the input variables the definitional clauses
therefore have exactly one extension, in which each base literal and each materialized literal
equals the function it names. By induction over the gate list each wire's form then equals the
wire's value, so the formula is satisfiable exactly when some legal input makes an observed
output differ or a restored wire change. Every model is nonetheless replayed by
:func:`symq.sat.miter._checked_model`; a model that is not a counterexample raises
:class:`~symq.errors.InternalInconsistency`.

**What differs from the archived XAG pilot** (PR #75, archived by #76, report
``research/symq-v2/XAG.md`` at commit ``d18e0183``; prototype at ``cb1bf8a6``):

1. *One shared variable space.* The pilot gave each circuit its own variable range and tied the
   inputs by equivalence clauses, so the two sides never shared an AND node or an XOR node.
   Here both circuits are encoded on the same input variables and through the same AND and
   parity tables: identical conjunctions on both sides are one variable, and an output pair
   whose forms coincide costs nothing.
2. *Hashed keys.* The pilot found duplicate ANDs by a linear scan of all AND nodes and cached
   XOR chain nodes on ``(min, max)`` literal pairs. Here parity forms are keyed by their whole
   ``int`` mask and conjunctions by their sorted literal tuple, both in dictionaries.
3. *One mask per output difference.* The pilot materialized each side's output form and XORed
   the two literals. Here the difference is one mask over the shared base literals: empty
   (no clause) when the forms coincide, one materialization otherwise.
4. *Materialization policies.* The pilot always folded a form left to right; ``nearest`` reuses
   an already materialized form.
5. *Constants and controls.* The pilot added ``input_constants`` as unit clauses after
   encoding and chained the AND of an MCX over its controls in gate order. Here constants are
   folded into the initial forms, controls are simplified as forms, and a conjunction of ``k``
   literals is one variable (the pilot's miter also did not encode ``assumption``).

What is **not** new: lazy materialization. The pilot already emitted a parity chain only when a
form was compared (and, unlike this module, emitted an AND definition only when a compared form
reached it; here an AND is defined when its gate is encoded, as in the default encoder). Like
the pilot this module emits no native XOR constraint: Glucose sees ordinary clauses.

The k-ary conjunctions and the sorted, simplified controls also differ from the default
encoder, so a measured difference cannot be attributed to the parity forms alone. No default,
engine choice or proof path uses this module, and it makes no performance claim.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from symq.circuit import Circuit
from symq.resources import Budget, Guard
from symq.sat import miter as _miter
from symq.sat._solve import solve_with_deadline
from symq.sat.encoding import (
    Contract,
    Encoder,
    SatUnavailable,
    SatVerdict,
    _solver_factory,
    solver_available,
    solver_name,
)
from symq.sat.miter import _checked_model, _validate_miter_inputs, observed_pairs

__all__ = [
    "NEAREST_WINDOW",
    "POLICIES",
    "ParityEncoder",
    "ParityMiter",
    "build_parity_miter",
    "check_parity_equivalence",
    "parity_miter_size",
]

POLICIES = ("whole", "nearest")
"""Materialization policies; see the module docstring."""

NEAREST_WINDOW = 128
"""Registered masks the ``nearest`` policy scans, most recent first.

Fixed before any measurement, to bound the cost of one control read; any registered mask gives
an exact literal, so the bound only limits how much reuse can be found."""

POLL_INTERVAL = 64
"""Gates, output pairs or new variables between two deadline polls."""

_CLAUSE_CHUNK = _miter._CLAUSE_CHUNK
"""Clauses handed to the solver between two deadline checks when a deadline is set."""


class _DeadlineReached(Exception):
    """Private signal: the deadline passed while the parity miter was being encoded."""


def _bit_index(single: int) -> int:
    """Index of the only set bit of ``single``."""
    return single.bit_length() - 1


@dataclass
class ParityEncoder:
    """Parity forms over shared base literals, with hashed parity and conjunction tables.

    ``cnf`` is an ordinary :class:`~symq.sat.Encoder`, used only to allocate variables and hold
    clauses, so sizes are counted exactly as for the default miter. A wire's state is a pair of
    lists ``(masks, constants)`` owned by the caller; the tables are shared by every circuit
    encoded with the same instance, which is what lets the two sides of a miter meet.
    """

    width: int
    policy: str = "whole"
    checkpoint: Callable[[], None] | None = None
    cnf: Encoder = field(default_factory=Encoder)
    inputs: list[int] = field(init=False)
    base: list[int] = field(init=False)
    """``base[i]`` is the positive CNF variable of base literal ``i``."""
    stats: dict[str, int] = field(init=False)

    def __post_init__(self) -> None:
        if self.policy not in POLICIES:
            raise ValueError(f"policy must be one of {POLICIES}, not {self.policy!r}")
        if type(self.width) is not int or self.width < 1:
            raise ValueError("width must be a positive integer")
        self.inputs = [self.cnf.new() for _ in range(self.width)]
        self.base = list(self.inputs)
        self._parity: dict[int, int] = {}
        self._recent: list[int] = []
        self._ands: dict[tuple[int, ...], int] = {}
        self._work = 0
        self.stats = {"and_variables": 0, "xor_variables": 0, "materialized_masks": 0,
                      "parity_hits": 0, "nearest_reuses": 0, "constant_differences": 0,
                      "difference_literals": 0}

    # --- resources ------------------------------------------------------------------------

    def _tick(self) -> None:
        """Count one unit of work and poll the checkpoint every ``POLL_INTERVAL`` units."""
        self._work += 1
        if self.checkpoint is not None and self._work % POLL_INTERVAL == 0:
            self.checkpoint()

    # --- forms ------------------------------------------------------------------------------

    def initial(self, constants: dict[int, int]) -> tuple[list[int], list[int]]:
        """Initial forms: input ``w`` is base literal ``w``, a contract constant is a constant."""
        masks = [0 if wire in constants else 1 << wire for wire in range(self.width)]
        values = [constants.get(wire, 0) for wire in range(self.width)]
        return masks, values

    def run(self, circuit: Circuit, masks: list[int], constants: list[int]) -> None:
        """Apply the gates of ``circuit`` (already validated) to the forms, in place."""
        checkpoint = self.checkpoint
        for index, gate in enumerate(circuit.gates):
            if checkpoint is not None and index % POLL_INTERVAL == 0:
                checkpoint()
            self._apply_gate(masks, constants, gate.qubits)
        if checkpoint is not None:
            checkpoint()

    def _apply_gate(self, masks: list[int], constants: list[int],
                    qubits: tuple[int, ...]) -> None:
        target = qubits[-1]
        if len(qubits) == 1:
            constants[target] ^= 1
            return
        if len(qubits) == 2:
            self._cx(masks, constants, qubits[0], target)
            return
        controls: dict[int, int] = {}
        for control in qubits[:-1]:
            mask, value = masks[control], constants[control]
            if mask == 0:
                if value == 0:
                    return  # a constant-zero control: the gate never fires
                continue  # a constant-one control drops out of the conjunction
            seen = controls.get(mask)
            if seen is None:
                controls[mask] = value
            elif seen != value:
                return  # f AND NOT f is zero
        if not controls:
            constants[target] ^= 1
            return
        if len(controls) == 1:
            ((mask, value),) = controls.items()
            masks[target] ^= mask
            constants[target] ^= value
            return
        literals = [self.literal(mask, value) for mask, value in controls.items()]
        masks[target] ^= 1 << self.conjunction(literals)

    def _cx(self, masks: list[int], constants: list[int], control: int, target: int) -> None:
        masks[target] ^= masks[control]
        constants[target] ^= constants[control]

    # --- clauses ----------------------------------------------------------------------------

    def literal(self, mask: int, constant: int) -> int:
        """One literal equal to the form ``constant XOR mask``; ``mask`` must be nonzero."""
        variable = self.materialize(mask)
        return -variable if constant else variable

    def materialize(self, mask: int) -> int:
        """A positive variable equal to the XOR of the base literals of ``mask`` (nonzero)."""
        if mask <= 0:
            raise ValueError("only a nonzero mask has a literal")
        if mask & (mask - 1) == 0:
            return self.base[_bit_index(mask)]
        cached = self._parity.get(mask)
        if cached is not None:
            self.stats["parity_hits"] += 1
            return cached
        if self.policy == "nearest":
            return self._nearest(mask)
        return self._chain(mask)

    def _register(self, mask: int, variable: int) -> None:
        self._parity[mask] = variable
        self._recent.append(mask)
        self.stats["materialized_masks"] += 1

    def _xor2(self, left: int, right: int) -> int:
        """A fresh variable ``out <-> left XOR right`` for two positive variables."""
        out = self.cnf.new()
        add = self.cnf.add
        add(-out, left, right)
        add(-out, -left, -right)
        add(out, -left, right)
        add(out, left, -right)
        self.stats["xor_variables"] += 1
        self._tick()
        return out

    def _chain(self, mask: int) -> int:
        """Left-to-right chain over ascending base indices, every prefix registered."""
        low = mask & -mask
        prefix = low
        accumulated = self.base[_bit_index(low)]
        rest = mask ^ low
        while rest:
            low = rest & -rest
            rest ^= low
            prefix |= low
            cached = self._parity.get(prefix)
            if cached is None:
                cached = self._xor2(accumulated, self.base[_bit_index(low)])
                self._register(prefix, cached)
            accumulated = cached
        return accumulated

    def _closest(self, mask: int) -> int | None:
        """The registered mask nearest to ``mask`` in the window, if strictly useful."""
        best, distance = None, mask.bit_count()
        recent = self._recent
        for position in range(len(recent) - 1, max(-1, len(recent) - 1 - NEAREST_WINDOW), -1):
            candidate = recent[position]
            gap = (mask ^ candidate).bit_count()
            if gap < distance:
                best, distance = candidate, gap
                if gap == 1:
                    break
        return best

    def _nearest(self, mask: int) -> int:
        """``A = B xor (A xor B)`` for the closest registered ``B``, iterated on the rest."""
        steps: list[tuple[int, int]] = []
        current = mask
        while True:
            if current & (current - 1) == 0:
                variable = self.base[_bit_index(current)]
                break
            cached = self._parity.get(current)
            if cached is not None:
                self.stats["parity_hits"] += 1
                variable = cached
                break
            reuse = self._closest(current)
            if reuse is None:
                variable = self._chain(current)
                break
            steps.append((current, reuse))
            current ^= reuse
        for whole, reuse in reversed(steps):
            variable = self._xor2(self._parity[reuse], variable)
            self._register(whole, variable)
            self.stats["nearest_reuses"] += 1
        return variable

    def conjunction(self, literals: Sequence[int]) -> int:
        """Base index of ``AND(literals)`` (two or more distinct variables), hashed when sorted."""
        key = tuple(sorted(literals))
        index = self._ands.get(key)
        if index is not None:
            return index
        variable = self.cnf.new()
        add = self.cnf.add
        for literal in key:
            add(-variable, literal)
        add(variable, *(-literal for literal in key))
        self.base.append(variable)
        index = len(self.base) - 1
        self._ands[key] = index
        self.stats["and_variables"] += 1
        self._tick()
        return index

    def difference(self, mask: int, constant: int, out: list[int]) -> None:
        """Append the literal of the difference form ``constant XOR mask``, if not zero."""
        if mask == 0:
            self.stats["constant_differences"] += 1
            if constant:
                out.append(self.cnf.true())  # the pair differs on every legal input
            return
        out.append(self.literal(mask, constant))


@dataclass
class ParityMiter:
    """A built parity miter: clauses, the difference literals and the input variables."""

    encoder: Encoder
    difference: list[int]
    inputs: list[int]
    """``inputs[wire]`` is the variable holding the shared input value of that wire."""
    policy: str
    stats: dict[str, int]

    def close(self) -> None:
        """Add the miter clause: some difference holds (``NOT true`` when none can)."""
        if self.difference:
            self.encoder.add(*self.difference)
        else:
            self.encoder.add(-self.encoder.true())


def _check_policy(policy: object) -> str:
    if not isinstance(policy, str) or policy not in POLICIES:
        raise ValueError(f"policy must be one of {POLICIES}, not {policy!r}")
    return policy


def _encode_parity_miter(left: Circuit, right: Circuit, contract: Contract,
                         parity: ParityEncoder) -> ParityMiter:
    """Encode inputs that ``_validate_miter_inputs`` accepted earlier in the same call.

    ``parity`` is created by the caller, so that a deadline reached during the encoding can
    still report the size of the partial encoding.
    """
    checkpoint = parity.checkpoint
    encoder = parity.cnf
    constants = dict(contract.input_constants)
    start_masks, start_constants = parity.initial(constants)
    left_masks, left_constants = list(start_masks), list(start_constants)
    right_masks, right_constants = list(start_masks), list(start_constants)
    parity.run(left, left_masks, left_constants)
    parity.run(right, right_masks, right_constants)

    inputs = parity.inputs
    for wire, value in sorted(constants.items()):
        encoder.add(inputs[wire] if value else -inputs[wire])
    if contract.assumption is not None:
        from symq.sat.assumptions import tseitin

        encoder.add(tseitin(contract.assumption, encoder, lambda name: inputs[int(name[2:])]))

    differences: list[int] = []
    for index, (left_wire, right_wire) in enumerate(observed_pairs(contract, left.width)):
        if checkpoint is not None and index % POLL_INTERVAL == 0:
            checkpoint()
        parity.difference(left_masks[left_wire] ^ right_masks[right_wire],
                          left_constants[left_wire] ^ right_constants[right_wire], differences)
    for wire in contract.restored_wires:
        for masks, values in ((left_masks, left_constants), (right_masks, right_constants)):
            parity.difference(masks[wire] ^ start_masks[wire],
                              values[wire] ^ start_constants[wire], differences)
    if checkpoint is not None:
        checkpoint()
    unique = list(dict.fromkeys(differences))
    parity.stats["difference_literals"] = len(unique)
    return ParityMiter(encoder, unique, list(inputs), parity.policy, parity.stats)


def build_parity_miter(left: Circuit, right: Circuit, contract: Contract | None = None, *,
                       policy: str = "whole") -> ParityMiter:
    """Validate the inputs and encode the parity miter (the miter clause is not yet added)."""
    policy = _check_policy(policy)
    contract = contract if contract is not None else Contract()
    _validate_miter_inputs(left, right, contract)
    return _encode_parity_miter(left, right, contract, ParityEncoder(left.width, policy))


def parity_miter_size(left: Circuit, right: Circuit, contract: Contract | None = None, *,
                      policy: str = "whole") -> dict[str, int]:
    """Variables and clauses of the closed parity miter, with the encoder's counters."""
    miter = build_parity_miter(left, right, contract, policy=policy)
    miter.close()
    return {"variables": miter.encoder.next_variable - 1, "clauses": len(miter.encoder.clauses),
            **miter.stats}


_UNAPPLIED = _miter._UNAPPLIED


def check_parity_equivalence(left: Circuit, right: Circuit, contract: Contract | None = None,
                             budget: Budget | None = None, *, policy: str = "whole"
                             ) -> SatVerdict:
    """Decide the classical miter with the parity encoding; the protocol of the default miter.

    Mirrors :func:`symq.sat.check_sat_equivalence`: inputs (and ``policy``) are validated
    whatever the budget; one entry-time deadline is shared by every phase; with a deadline the
    encoding polls it and the clauses are loaded in chunks; a deadline that passes in any phase,
    or a decisive answer that completes after it, gives ``inconclusive``. ``equivalent`` comes
    only from the solver's UNSAT of the closed formula, and every ``different`` is a model
    replayed through ``Circuit.run`` against the contract. Only ``max_seconds`` applies; the
    other limits that are set are named in ``ignored_limits``.
    """
    started = time.perf_counter()
    policy = _check_policy(policy)
    guard = Guard(budget)
    deadline = guard.deadline
    ignored = tuple(name for name in _UNAPPLIED if getattr(guard.budget, name) is not None)
    if not solver_available():
        raise SatUnavailable("no interruptible SAT solver installed: pip install python-sat")
    contract = contract if contract is not None else Contract()

    def expired() -> bool:
        return deadline is not None and time.perf_counter() >= deadline

    def poll() -> None:
        if expired():
            raise _DeadlineReached

    _validate_miter_inputs(left, right, contract)
    factory = _solver_factory()
    if factory is None:
        raise SatUnavailable("no interruptible SAT solver installed: pip install python-sat")
    name = solver_name(factory)
    parity = ParityEncoder(left.width, policy, None if deadline is None else poll)
    encoder = parity.cnf

    def verdict(outcome: str, detail: str = "") -> SatVerdict:
        return SatVerdict(outcome, clauses=len(encoder.clauses),
                          variables=encoder.next_variable - 1, detail=detail, solver=name)

    def finish(result: SatVerdict) -> SatVerdict:
        result.seconds = time.perf_counter() - started
        result.ignored_limits = ignored
        return result

    try:
        miter = _encode_parity_miter(left, right, contract, parity)
    except _DeadlineReached:
        # The counts are those of the partial encoding: what was built before the deadline.
        return finish(verdict("inconclusive", "wall-clock budget exhausted during encoding"))
    miter.close()

    if expired():
        return finish(verdict("inconclusive", "wall-clock budget exhausted during encoding"))
    clauses = encoder.clauses
    chunked = deadline is not None and len(clauses) > _CLAUSE_CHUNK
    solver = factory(bootstrap_with=clauses[:_CLAUSE_CHUNK] if chunked else clauses)
    try:
        # As in the default miter, only a fully loaded formula may be solved.
        loaded = _CLAUSE_CHUNK if chunked else len(clauses)
        while loaded < len(clauses) and not expired():
            solver.append_formula(clauses[loaded:loaded + _CLAUSE_CHUNK], no_return=True)
            loaded += _CLAUSE_CHUNK
        if loaded < len(clauses) or expired():
            return finish(verdict("inconclusive", "wall-clock budget exhausted during solver setup"))
        answer, timed_out = solve_with_deadline(solver, deadline)
        if timed_out:
            result = verdict("inconclusive", "wall-clock budget exhausted")
        elif answer is None:
            result = verdict("inconclusive", "solver returned no answer within its conflict budget")
        elif answer is False:
            result = verdict("equivalent", "within budget")
        elif answer is True:
            model = solver.get_model()
            if expired():
                result = verdict("inconclusive", "wall-clock budget exhausted during model extraction")
            else:
                result = _checked_model(left, right, contract, model, miter.inputs, encoder, name)
                if expired():
                    result = verdict("inconclusive", "wall-clock budget exhausted during witness replay")
        else:
            result = verdict("inconclusive", "unexpected SAT solver response")
    finally:
        solver.delete()
    if expired() and result.outcome != "inconclusive":
        result = verdict("inconclusive", "wall-clock budget exhausted during solver cleanup")
    return finish(result)
