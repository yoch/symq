"""Opt-in local canonicalization of the classical SAT miter (research; the default is unchanged).

``symq.sat`` encodes a miter exactly as described in :mod:`symq.sat.encoding`, and that encoding
is pinned: proof bundles regenerate and hash its CNF (``symq.labs.miter_cnf``), and
``formal/symq_runtime/GateCNF.lean`` models only its binary AND/XOR clauses. This module leaves
it alone. It builds the same shared-input miter with three switches, each independent of the
others, so that each can be measured on its own:

* ``fold_constants`` (a): a wire named in ``Contract.input_constants`` starts the gate loop as
  the true or false literal instead of its input variable. The input variable is still
  allocated and still receives its unit clause, so a model still carries the witness bit, and
  the contract's assumption is still stated over the input variables. A restored wire is
  compared with the literal the gate loop started from; under the unit clause that literal and
  the input variable are equal.
* ``sort_controls`` (b): the control literals of a gate are put in a canonical form before the
  AND is built: true literals dropped, repeats dropped, a false literal or a complementary pair
  giving false, and three or more remaining literals sorted by variable (then sign). Gates
  whose controls are a permutation of each other then share their AND chain. Two literals are
  left in gate order: a binary AND is already hashed on the unordered pair, so swapping them
  would only reorder the literals of its clauses.
* ``kary_and`` (c): a conjunction of ``k >= 3`` distinct literals gets one fresh variable and
  ``k + 1`` clauses, hashed on the sorted literal tuple, instead of a chain of ``k - 1`` binary
  ANDs. Constants, repeats and complementary pairs are folded as in (b) first; without (b) the
  remaining literals keep the gate's order.

With every switch off, :func:`build_options_miter` emits exactly the clauses, in the same order,
of :func:`symq.sat.build_miter`; the tests check that clause for clause. A switch changes the
formula, never the question: the CNF is satisfiable exactly when the declared miter has a
counterexample, every ``different`` is replayed by :func:`symq.sat.miter._checked_model`, and an
expired deadline is ``inconclusive``. No default, engine choice or proof path uses this module,
and it makes no performance claim.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import product

from symq.circuit import Circuit
from symq.resources import Budget, Guard
from symq.sat._solve import solve_with_deadline
from symq.sat.encoding import (
    Contract,
    Encoder,
    SatUnavailable,
    SatVerdict,
    _poll_gates,
    _solver_factory,
    solver_available,
    solver_name,
)
from symq.sat.miter import (
    _CLAUSE_CHUNK,
    _UNAPPLIED,
    Miter,
    _checked_model,
    _validate_miter_inputs,
    observed_pairs,
)

__all__ = [
    "ALL_OPTIONS",
    "CanonicalEncoder",
    "EncoderOptions",
    "PhaseTimes",
    "build_options_miter",
    "check_options_equivalence",
    "miter_size",
    "timed_check_options_equivalence",
]


@dataclass(frozen=True)
class EncoderOptions:
    """Which of the three local canonicalizations to apply; all off is the default encoding."""

    fold_constants: bool = False
    sort_controls: bool = False
    kary_and: bool = False

    def __post_init__(self) -> None:
        for name in ("fold_constants", "sort_controls", "kary_and"):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"{name} must be a bool")

    @property
    def label(self) -> str:
        """``default`` or the switched-on options joined by ``+`` (``fold+sort+kary``)."""
        names = [name for name, on in (("fold", self.fold_constants),
                                       ("sort", self.sort_controls),
                                       ("kary", self.kary_and)) if on]
        return "+".join(names) or "default"


ALL_OPTIONS: tuple[EncoderOptions, ...] = tuple(
    EncoderOptions(fold, sort, kary) for fold, sort, kary in product((False, True), repeat=3))
"""The eight combinations, all off first."""


def _literal_order(literal: int) -> tuple[int, int]:
    """Canonical order of literals: by variable, the negative literal first."""
    return abs(literal), literal


class CanonicalEncoder(Encoder):
    """An :class:`~symq.sat.Encoder` whose conjunctions follow ``options``.

    With ``sort_controls`` and ``kary_and`` off, :meth:`conjunction` is the inherited chain, so
    this encoder then emits exactly what the base class emits.
    """

    def __init__(self, options: EncoderOptions | None = None) -> None:
        super().__init__()
        options = EncoderOptions() if options is None else options
        if not isinstance(options, EncoderOptions):
            raise TypeError("options must be EncoderOptions")
        self.options = options
        self._kary: dict[tuple[int, ...], int] = {}

    def constant(self, value: int) -> int:
        """The literal of a constant input bit: true for 1, false for 0."""
        true = self.true()
        return true if value else -true

    def canonical(self, literals: Sequence[int]) -> list[int] | None:
        """Distinct non-constant literals of a conjunction, or ``None`` when it is false.

        With ``sort_controls``, three or more literals are put in canonical order; otherwise,
        and always for one or two literals (``and_gate`` hashes the unordered pair), the given
        order is kept.
        """
        true = self.true()
        seen: set[int] = set()
        kept: list[int] = []
        for literal in literals:
            if literal == true:
                continue
            if literal == -true or -literal in seen:
                return None
            if literal not in seen:
                seen.add(literal)
                kept.append(literal)
        if self.options.sort_controls and len(kept) >= 3:
            kept.sort(key=_literal_order)
        return kept

    def kary_conjunction(self, literals: Sequence[int]) -> int:
        """One variable ``out <-> AND(literals)``: ``(-out, l)`` per literal, one ``(out, -l...)``.

        ``literals`` are distinct, non-constant and free of complementary pairs (the output of
        :meth:`canonical`); the node is hashed on their sorted tuple.
        """
        key = tuple(sorted(literals, key=_literal_order))
        out = self._kary.get(key)
        if out is None:
            out = self.new()
            for literal in key:
                self.add(-out, literal)
            self.add(out, *(-literal for literal in key))
            self._kary[key] = out
        return out

    def conjunction(self, literals: list[int]) -> int:
        options = self.options
        if not (options.sort_controls or options.kary_and):
            return super().conjunction(literals)
        true = self.true()
        kept = self.canonical(literals)
        if kept is None:
            return -true
        if options.kary_and and len(kept) >= 3:
            return self.kary_conjunction(kept)
        result = true
        for literal in kept:
            result = self.and_gate(result, literal)
        return result


def _encode_gates(encoder: Encoder, circuit: Circuit, initial: list[int],
                  checkpoint: Callable[[], None] | None) -> list[int]:
    """The gate loop of ``symq.sat.encoding._encode_validated``, from given initial literals."""
    current = list(initial)
    gates = circuit.gates if checkpoint is None else _poll_gates(circuit.gates, checkpoint)
    for gate in gates:
        *controls, target = gate.qubits
        active = encoder.conjunction([current[control] for control in controls])
        current[target] = encoder.xor_gate(current[target], active)
    return current


def _encode_options_miter(left: Circuit, right: Circuit, contract: Contract,
                          encoder: CanonicalEncoder,
                          checkpoint: Callable[[], None] | None) -> Miter:
    """``symq.sat.miter._encode_miter`` with the encoder's options; same order of emission.

    The inputs were validated by ``_validate_miter_inputs`` immediately before.
    """
    inputs = [encoder.new() for _ in range(left.width)]
    initial = list(inputs)
    if encoder.options.fold_constants:
        for wire, value in sorted(contract.input_constants.items()):
            initial[wire] = encoder.constant(value)
    final_left = _encode_gates(encoder, left, initial, checkpoint)
    # Both circuits start from the same literals: no tying clauses, and every common
    # sub-circuit is encoded once thanks to the encoder's structural hashing.
    final_right = _encode_gates(encoder, right, initial, checkpoint)

    for wire, value in sorted(contract.input_constants.items()):
        encoder.add(inputs[wire] if value else -inputs[wire])
    if contract.assumption is not None:
        from symq.sat.assumptions import tseitin

        encoder.add(tseitin(contract.assumption, encoder, lambda name: inputs[int(name[2:])]))

    differences: list[int] = []
    for left_wire, right_wire in observed_pairs(contract, left.width):
        differences.append(encoder.xor_gate(final_left[left_wire], final_right[right_wire]))
    for wire in contract.restored_wires:
        for final in (final_left, final_right):
            differences.append(encoder.xor_gate(final[wire], initial[wire]))
    return Miter(encoder, differences, list(inputs))


def _require_options(options: EncoderOptions) -> None:
    if not isinstance(options, EncoderOptions):
        raise TypeError("options must be EncoderOptions")


def build_options_miter(left: Circuit, right: Circuit, contract: Contract | None = None, *,
                        options: EncoderOptions | None = None,
                        checkpoint: Callable[[], None] | None = None) -> Miter:
    """The shared-input miter of :func:`symq.sat.build_miter`, encoded with ``options``.

    ``checkpoint`` is called on entry, after validation, every 64 gates of each circuit and after
    the last gate of each, as in ``build_miter``. The difference clause is not added.
    """
    options = EncoderOptions() if options is None else options
    _require_options(options)
    contract = contract or Contract()
    if checkpoint is not None:
        checkpoint()
    _validate_miter_inputs(left, right, contract)
    if checkpoint is not None:
        checkpoint()
    return _encode_options_miter(left, right, contract, CanonicalEncoder(options), checkpoint)


def miter_size(left: Circuit, right: Circuit, contract: Contract | None = None, *,
               options: EncoderOptions | None = None) -> tuple[int, int]:
    """``(variables, clauses)`` of the closed formula, difference clause included.

    These are the counts a :class:`~symq.sat.SatVerdict` reports for a decided query.
    """
    miter = build_options_miter(left, right, contract, options=options)
    return miter.encoder.next_variable - 1, len(miter.encoder.clauses) + 1


class _DeadlineReached(Exception):
    """Private signal: the deadline passed while the miter was being encoded."""


@dataclass
class PhaseTimes:
    """Seconds spent in each phase of one call; ``None`` for a phase that was not reached.

    ``setup`` covers the guard, validation and solver choice; ``encode`` the miter and its
    difference clause; ``solve`` solver construction, clause loading and solving; ``replay``
    model extraction and the witness check (``different`` only).
    """

    setup: float | None = None
    encode: float | None = None
    solve: float | None = None
    replay: float | None = None

    def to_dict(self) -> dict[str, float | None]:
        return {"setup": self.setup, "encode": self.encode, "solve": self.solve,
                "replay": self.replay}


def timed_check_options_equivalence(
    left: Circuit, right: Circuit, contract: Contract | None = None,
    budget: Budget | None = None, *, options: EncoderOptions | None = None,
) -> tuple[SatVerdict, PhaseTimes]:
    """:func:`check_options_equivalence` and the time spent in each of its phases.

    The control flow is that of :func:`symq.sat.check_sat_equivalence`: one entry-time deadline
    for every phase, polled every 64 gates and between clause chunks; any expiry gives
    ``inconclusive``, and a decisive answer completed after the deadline is discarded.
    """
    started = time.perf_counter()
    options = EncoderOptions() if options is None else options
    _require_options(options)
    phases = PhaseTimes()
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
    encoder = CanonicalEncoder(options)

    def verdict(outcome: str, detail: str = "") -> SatVerdict:
        return SatVerdict(outcome, clauses=len(encoder.clauses),
                          variables=encoder.next_variable - 1, detail=detail, solver=name)

    def finish(result: SatVerdict) -> tuple[SatVerdict, PhaseTimes]:
        result.seconds = time.perf_counter() - started
        result.ignored_limits = ignored
        return result, phases

    mark = time.perf_counter()
    phases.setup = mark - started
    try:
        miter = _encode_options_miter(left, right, contract, encoder,
                                      None if deadline is None else poll)
    except _DeadlineReached:
        return finish(verdict("inconclusive", "wall-clock budget exhausted during encoding"))
    encoder.add(*miter.difference)
    now = time.perf_counter()
    phases.encode, mark = now - mark, now
    if expired():
        return finish(verdict("inconclusive", "wall-clock budget exhausted during encoding"))

    clauses = encoder.clauses
    chunked = deadline is not None and len(clauses) > _CLAUSE_CHUNK
    solver = factory(bootstrap_with=clauses[:_CLAUSE_CHUNK] if chunked else clauses)
    try:
        # Only a solver holding every clause may be asked: a partial load is a weaker formula.
        loaded = _CLAUSE_CHUNK if chunked else len(clauses)
        while loaded < len(clauses) and not expired():
            solver.append_formula(clauses[loaded:loaded + _CLAUSE_CHUNK], no_return=True)
            loaded += _CLAUSE_CHUNK
        if loaded < len(clauses) or expired():
            return finish(verdict("inconclusive",
                                  "wall-clock budget exhausted during solver setup"))
        answer, timed_out = solve_with_deadline(solver, deadline)
        now = time.perf_counter()
        phases.solve, mark = now - mark, now
        if timed_out:
            result = verdict("inconclusive", "wall-clock budget exhausted")
        elif answer is None:
            result = verdict("inconclusive",
                             "solver returned no answer within its conflict budget")
        elif answer is False:
            result = verdict("equivalent", "within budget")
        elif answer is True:
            model = solver.get_model()
            if expired():
                result = verdict("inconclusive",
                                 "wall-clock budget exhausted during model extraction")
            else:
                result = _checked_model(left, right, contract, model, miter.inputs, encoder,
                                        name)
                if expired():
                    result = verdict("inconclusive",
                                     "wall-clock budget exhausted during witness replay")
            phases.replay = time.perf_counter() - mark
        else:
            result = verdict("inconclusive", "unexpected SAT solver response")
    finally:
        solver.delete()
    if expired() and result.outcome != "inconclusive":
        result = verdict("inconclusive", "wall-clock budget exhausted during solver cleanup")
    return finish(result)


def check_options_equivalence(left: Circuit, right: Circuit, contract: Contract | None = None,
                              budget: Budget | None = None, *,
                              options: EncoderOptions | None = None) -> SatVerdict:
    """Decide the declared classical miter with the encoding selected by ``options``.

    The theorem, the contract, the outcomes, their ``detail`` strings and their guarantees are
    those of :func:`symq.sat.check_sat_equivalence`; only the CNF differs.
    """
    return timed_check_options_equivalence(left, right, contract, budget, options=options)[0]
