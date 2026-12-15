"""Untrusted DRUP-to-positive-LRAT elaboration and fresh proof-logging SAT producer.

All positive output must pass lrat_rup, which imports none of this module. The
SAT solver and both elaboration methods below are untrusted producers: an
elaborated trace is only a proposal until the kernel accepts it, so a defect
here can lose a proof but cannot create one. General RAT-only additions are not
supported. Both methods emit standard addition-only positive-hint LRAT.

``method='watched'`` (the default) replays the trace on a search database with
two watched literals per clause and a persistent top-level (level-0)
assignment. Deletion instructions are applied to that search database only:
the emitted trace stays addition-only, because keeping more clauses cannot
invalidate a RUP step. A deletion of a clause that currently justifies a
top-level literal, or is the top-level conflict, is skipped (drat-trim does the
same for unit deletions). If a lemma is not RUP on the reduced database, every
deleted clause is restored and the step is retried, so the method accepts
exactly the traces that ``'scan'`` accepts. Each step keeps only the hints that
conflict analysis reaches, in trail order. With ``trim=True`` (its default) a
backward pass keeps only the lemmas reachable through hints from the final
empty clause, and renumbers them contiguously after the input clauses.

``method='scan'`` is the previous elaborator, kept byte-for-byte for
differential testing: each step reruns full passes over a database that never
shrinks (deletions are validated but ignored) until a fixpoint, and keeps every
unit it finds as a hint.

Both methods refuse non-RUP additions, an addition after the final
contradiction and a trace that never derives the empty clause (``NonRupProof``),
refuse malformed lines (bad tokens, duplicate literals, out-of-range variables,
non-ASCII text) with ``lrat_rup.InvalidProof``, and raise ``lrat_rup.ProofLimit``
on size, step, visit or time limits. Neither returns a checked proof: callers
must run the kernel.
"""
from __future__ import annotations

import hashlib
import time
from threading import Timer

from symq.labs import lrat_rup as kernel

METHODS = ('watched', 'scan')
"""Supported elaboration methods; ``'scan'`` is the earlier algorithm, kept as a reference."""
DEFAULT_METHOD = 'watched'
_BATCH = 4096


class NonRupProof(ValueError):
    """A returned trace cannot be elaborated within the supported proof system."""


def _rup_hints(database, clause, meter):
    # Deliberately a clause-searching producer, separate from the ordered-hint kernel.
    values = {abs(literal): literal < 0 for literal in clause}
    hints = []
    while True:
        progress = False
        for identifier, row in enumerate(database, 1):
            meter.tick()
            satisfied = False
            unknown = []
            for literal in row:
                meter.tick()
                truth = values.get(abs(literal))
                if truth is None:
                    unknown.append(literal)
                elif truth == (literal > 0):
                    satisfied = True
                    break
            if satisfied:
                continue
            if not unknown:
                return hints + [identifier]
            if len(unknown) == 1:
                literal = unknown[0]
                values[abs(literal)] = literal > 0
                hints.append(identifier)
                progress = True
        if not progress:
            return None


def _elaborate_scan(cnf: str, drup: list[str], meter: kernel.Meter) -> str:
    """The previous elaborator, unchanged: fixpoint rescans, deletions ignored."""
    variables, initial = kernel.parse_dimacs(cnf, meter)
    if type(drup) is not list:
        raise NonRupProof('proof logging did not return an exact list')
    if len(drup) > meter.limits.max_steps:
        raise kernel.ProofLimit('raw trace step limit')
    database = list(initial)
    lines = []
    size = 0
    consumed = 0
    finished = False
    for raw in drup:
        meter.text(raw)
        consumed += len(raw)
        if consumed > meter.limits.max_bytes:
            raise kernel.ProofLimit('raw trace byte limit')
        words = raw.split()
        if not words:
            raise NonRupProof('empty raw trace instruction')
        deletion = words[0] == 'd'
        tokens = [kernel._integer(token, meter) for token in words[int(deletion):]]
        if not tokens or tokens[-1] != 0 or 0 in tokens[:-1]:
            raise NonRupProof('malformed raw trace clause')
        clause = kernel._clause(tokens[:-1], variables, meter)
        if deletion:
            continue
        if finished:
            raise NonRupProof('raw addition after final contradiction')
        hints = _rup_hints(database, clause, meter)
        if hints is None:
            raise NonRupProof('trace addition is not RUP; general RAT is unsupported')
        identifier = len(database) + 1
        line = f'{identifier} ' + ' '.join(map(str, clause)) + ' 0 ' + ' '.join(map(str, hints)) + ' 0\n'
        size += len(line)
        if size > meter.limits.max_bytes or len(database) >= meter.limits.max_clauses:
            raise kernel.ProofLimit('elaborated proof size limit')
        lines.append(line)
        database.append(clause)
        finished = not clause
    if not finished:
        # Solvers may report no learned clauses when loading the CNF already
        # finds a unit conflict. Derive this step rather than trusting UNSAT.
        hints = _rup_hints(database, (), meter)
        if hints is None:
            raise NonRupProof('trace does not derive the empty clause')
        line = f'{len(database) + 1} 0 ' + ' '.join(map(str, hints)) + ' 0\n'
        size += len(line)
        if size > meter.limits.max_bytes or len(database) >= meter.limits.max_clauses:
            raise kernel.ProofLimit('final proof size limit')
        lines.append(line)
    proof = ''.join(lines)
    meter.tick()
    meter.check_time()
    return proof


class _Propagator:
    """The producer's search database: two watched literals over a level-0 trail.

    Literals index ``value`` and ``watches`` directly: a negative literal wraps
    around the end of a list of length ``2 * variables + 1``. Level 0 holds the
    unit-propagation closure of the active clauses and never backtracks; one
    lemma check pushes its negation as level 1 and backtracks afterwards.
    Clause literals are kept in mutable lists whose first two entries are the
    watched literals; the clause text the LRAT trace prints is stored apart.
    """

    def __init__(self, variables: int, meter: kernel.Meter):
        size = 2 * variables + 1
        meter.tick(variables + 1)
        self.meter = meter
        self.value = [0] * size
        self.watches: list[list[int] | None] = [None] * size
        self.reason = [0] * (variables + 1)
        self.position = [0] * (variables + 1)
        self.stamp = [0] * (variables + 1)
        self.epoch = 0
        self.trail: list[int] = []
        self.head = 0
        self.clauses: list[list[int]] = [[]]
        self.attached = [False]
        self.keys: dict[tuple[int, ...], list[int]] = {}
        self.deleted: list[int] = []
        self.conflict = 0  # a clause falsified at level 0, once one exists

    def add(self, clause: tuple[int, ...]) -> int:
        identifier = len(self.clauses)
        self.meter.tick(len(clause) + 1)
        self.clauses.append(list(clause))
        self.attached.append(False)
        self.keys.setdefault(tuple(sorted(clause)), []).append(identifier)
        self._attach(identifier)
        return identifier

    def _attach(self, identifier: int) -> None:
        if self.conflict:
            return  # every later step is derived from that conflict; no watches needed
        literals = self.clauses[identifier]
        value = self.value
        first = second = -1
        for index, literal in enumerate(literals):
            truth = value[literal]
            if truth == 1:
                return  # satisfied at level 0 for good: never unit, never conflicting
            if truth == 0:
                if first < 0:
                    first = index
                else:
                    second = index
                    break
        if first < 0:
            self.conflict = identifier
        elif second < 0:
            self._assign(literals[first], identifier)
            self.conflict = self._propagate()
        else:
            literals[0], literals[first] = literals[first], literals[0]
            literals[1], literals[second] = literals[second], literals[1]
            for literal in literals[:2]:
                watching = self.watches[literal]
                if watching is None:
                    self.watches[literal] = [identifier]
                else:
                    watching.append(identifier)
            self.attached[identifier] = True

    def _assign(self, literal: int, reason: int) -> None:
        self.value[literal] = 1
        self.value[-literal] = -1
        variable = abs(literal)
        self.reason[variable] = reason
        self.position[variable] = len(self.trail)
        self.trail.append(literal)

    def _propagate(self) -> int:
        """Return a falsified clause, or 0 once every trail literal is propagated."""
        trail, value, watches = self.trail, self.value, self.watches
        clauses, reason, position = self.clauses, self.reason, self.position
        tick = self.meter.tick
        head = self.head
        # Visits are counted exactly but charged to the meter in batches, so the
        # clock is read at most once per watch list and per _BATCH visits.
        work = 0
        while head < len(trail):
            false = -trail[head]
            head += 1
            watching = watches[false]
            if not watching:
                continue
            if work >= _BATCH:
                tick(work)
                work = 0
            count = len(watching)
            i = j = 0
            while i < count:
                identifier = watching[i]
                i += 1
                literals = clauses[identifier]
                if literals[0] == false:
                    literals[0] = literals[1]
                    literals[1] = false
                other = literals[0]
                if value[other] == 1:
                    watching[j] = identifier
                    j += 1
                    work += 1
                    continue
                k = 2
                size = len(literals)
                while k < size and value[literals[k]] == -1:
                    k += 1
                work += k
                if k < size:
                    new = literals[k]
                    literals[1] = new
                    literals[k] = false
                    target = watches[new]
                    if target is None:
                        watches[new] = [identifier]
                    else:
                        target.append(identifier)
                    continue
                watching[j] = identifier
                j += 1
                if value[other] == -1:
                    del watching[j:i]  # entries from i on are still unvisited watchers
                    self.head = len(trail)
                    tick(work + 1)
                    return identifier
                value[other] = 1
                value[-other] = -1
                variable = other if other > 0 else -other
                reason[variable] = identifier
                position[variable] = len(trail)
                trail.append(other)
            del watching[j:]
        tick(work + 1)
        self.head = head
        return 0

    def _backtrack(self, length: int) -> None:
        value = self.value
        trail = self.trail
        self.meter.tick(len(trail) - length + 1)
        for literal in trail[length:]:
            value[literal] = 0
            value[-literal] = 0
        del trail[length:]
        self.head = length

    def _analyze(self, conflict: int, assumed: set[int]) -> list[int]:
        """Reasons the conflict depends on, in trail order, then the conflict.

        Under the negated lemma each listed clause is then unit (it forces the
        literal it was the reason for) and no listed clause is satisfied, which
        is the order the kernel replays; the conflict is falsified last.
        """
        self.epoch += 1
        epoch, stamp = self.epoch, self.stamp
        reason, position, value, clauses = self.reason, self.position, self.value, self.clauses
        chain: list[tuple[int, int]] = []
        pending = [conflict]
        work = 0
        while pending:
            literals = clauses[pending.pop()]
            work += len(literals) + 1
            for literal in literals:
                variable = literal if literal > 0 else -literal
                if stamp[variable] == epoch:
                    continue
                stamp[variable] = epoch
                if -literal in assumed:
                    continue
                cause = reason[variable]
                if cause == 0 or value[-literal] != 1:
                    raise NonRupProof('internal elaboration inconsistency')
                chain.append((position[variable], cause))
                pending.append(cause)
        self.meter.tick(work + len(chain))
        chain.sort()
        return [cause for _, cause in chain] + [conflict]

    def hints(self, clause: tuple[int, ...]) -> list[int] | None:
        """Positive RUP hints for ``clause`` over the active clauses, or None."""
        value = self.value
        self.meter.tick(len(clause) + 1)
        assumed = {-literal for literal in clause}
        earliest = 0
        for literal in clause:
            if value[literal] == 1 and (
                    not earliest
                    or self.position[abs(literal)] < self.position[abs(earliest)]):
                earliest = literal
        if earliest:
            # A lemma literal already holds at level 0: its earliest reason is
            # falsified by the negated lemma, and every literal it depends on
            # precedes it on the trail, where the negated lemma is consistent.
            return self._analyze(self.reason[abs(earliest)], assumed)
        if self.conflict:
            return self._analyze(self.conflict, assumed)
        level = len(self.trail)
        for literal in clause:
            if value[-literal] == 0:
                self._assign(-literal, 0)
        conflict = self._propagate()
        hints = self._analyze(conflict, assumed) if conflict else None
        self._backtrack(level)
        return hints

    def _protected(self, identifier: int) -> bool:
        if identifier == self.conflict:
            return True
        value, reason = self.value, self.reason
        return any(value[literal] == 1 and reason[abs(literal)] == identifier
                   for literal in self.clauses[identifier])

    def delete(self, clause: tuple[int, ...]) -> str:
        """Remove one active copy from the search database (never from the trace)."""
        candidates = self.keys.get(tuple(sorted(clause)))
        self.meter.tick(len(clause) + 1)
        if not candidates:
            return 'missing'
        for index in range(len(candidates) - 1, -1, -1):
            identifier = candidates[index]
            self.meter.tick(len(self.clauses[identifier]) + 1)
            if self._protected(identifier):
                continue
            candidates.pop(index)
            if self.attached[identifier]:
                literals = self.clauses[identifier]
                for literal in literals[:2]:
                    watching = self.watches[literal]
                    self.meter.tick(len(watching))
                    watching.remove(identifier)
                self.attached[identifier] = False
            self.deleted.append(identifier)
            return 'applied'
        return 'kept'

    def restore(self) -> int:
        """Put every deleted clause back: the reference database never deletes."""
        restored, self.deleted = self.deleted, []
        for identifier in restored:
            literals = self.clauses[identifier]
            self.meter.tick(len(literals) + 1)
            self.keys.setdefault(tuple(sorted(literals)), []).append(identifier)
            self._attach(identifier)
        return len(restored)


def _render(initial: int, steps: list, trim: bool, meter: kernel.Meter) -> tuple[str, int]:
    """Write the LRAT text; with ``trim``, keep only lemmas the final step reaches."""
    count = len(steps)
    if trim:
        keep = [False] * count
        keep[-1] = True
        for index in range(count - 1, -1, -1):
            if keep[index]:
                hints = steps[index][1]
                meter.tick(len(hints) + 1)
                for hint in hints:
                    if hint > initial:
                        keep[hint - initial - 1] = True
    else:
        keep = [True] * count
    renumbered = [0] * count
    lines = []
    size = 0
    identifier = initial
    for index, (clause, hints) in enumerate(steps):
        if not keep[index]:
            continue
        identifier += 1
        renumbered[index] = identifier
        mapped = [hint if hint <= initial else renumbered[hint - initial - 1] for hint in hints]
        meter.tick(len(clause) + len(hints) + 2)
        line = ' '.join(map(str, (identifier, *clause, 0, *mapped, 0))) + '\n'
        size += len(line)
        if size > meter.limits.max_bytes:
            raise kernel.ProofLimit('elaborated proof size limit')
        lines.append(line)
    return ''.join(lines), identifier - initial


def _elaborate_watched(cnf: str, drup: list[str], meter: kernel.Meter,
                       trim: bool) -> tuple[str, dict]:
    variables, initial = kernel.parse_dimacs(cnf, meter)
    if type(drup) is not list:
        raise NonRupProof('proof logging did not return an exact list')
    if len(drup) > meter.limits.max_steps:
        raise kernel.ProofLimit('raw trace step limit')
    search = _Propagator(variables, meter)
    for clause in initial:
        search.add(clause)
    report = {'method': 'watched', 'trimmed': trim, 'raw_additions': 0, 'raw_deletions': 0,
              'applied_deletions': 0, 'kept_deletions': 0, 'missing_deletions': 0,
              'fallbacks': 0, 'restored_clauses': 0}
    steps: list[tuple[tuple[int, ...], list[int]]] = []
    stored = 0
    consumed = 0
    finished = False

    def derive(clause):
        hints = search.hints(clause)
        if hints is None and search.deleted:
            # The solver deleted a clause this lemma needs. The trace is then not
            # DRUP-valid, but it remains RUP on the never-deleting reference database.
            report['fallbacks'] += 1
            report['restored_clauses'] += search.restore()
            hints = search.hints(clause)
        return hints

    for raw in drup:
        meter.text(raw)
        consumed += len(raw)
        if consumed > meter.limits.max_bytes:
            raise kernel.ProofLimit('raw trace byte limit')
        words = raw.split()
        if not words:
            raise NonRupProof('empty raw trace instruction')
        deletion = words[0] == 'd'
        tokens = [kernel._integer(token, meter) for token in words[int(deletion):]]
        if not tokens or tokens[-1] != 0 or 0 in tokens[:-1]:
            raise NonRupProof('malformed raw trace clause')
        clause = kernel._clause(tokens[:-1], variables, meter)
        if deletion:
            report['raw_deletions'] += 1
            if not finished:
                report[search.delete(clause) + '_deletions'] += 1
            continue
        if finished:
            raise NonRupProof('raw addition after final contradiction')
        report['raw_additions'] += 1
        hints = derive(clause)
        if hints is None:
            raise NonRupProof('trace addition is not RUP; general RAT is unsupported')
        # Untrimmed steps are held until the backward pass. Every integer prints as at least
        # two bytes, so this refuses only when the untrimmed text would exceed 2 * max_bytes.
        stored += len(clause) + len(hints) + 2
        if stored > meter.limits.max_bytes:
            raise kernel.ProofLimit('elaboration working-set limit')
        if len(initial) + len(steps) >= meter.limits.max_clauses:
            raise kernel.ProofLimit('elaborated proof size limit')
        steps.append((clause, hints))
        finished = not clause
        if not finished:
            search.add(clause)
    if not finished:
        # Solvers may report no learned clauses when loading the CNF already
        # finds a unit conflict. Derive this step rather than trusting UNSAT.
        hints = derive(())
        if hints is None:
            raise NonRupProof('trace does not derive the empty clause')
        if len(initial) + len(steps) >= meter.limits.max_clauses:
            raise kernel.ProofLimit('final proof size limit')
        steps.append(((), hints))
    proof, emitted = _render(len(initial), steps, trim, meter)
    report.update(forward_steps=len(steps), emitted_steps=emitted)
    meter.tick()
    meter.check_time()
    return proof, report


def _trim_option(method, trim) -> bool:
    if type(method) is not str or method not in METHODS:
        raise ValueError(f'elaboration method must be one of {METHODS}')
    if trim is None:
        return method == 'watched'
    if type(trim) is not bool:
        raise TypeError('trim must be a bool or None')
    if trim and method != 'watched':
        raise ValueError('trimming is implemented for the watched method only')
    return trim


def elaborate_drup_report(cnf: str, drup: list[str], *, limits: kernel.Limits | None = None,
                          absolute_deadline: float | None = None,
                          method: str = DEFAULT_METHOD, trim: bool | None = None) -> dict:
    """Like :func:`elaborate_drup`, with the LRAT text under ``'lrat'`` and counters.

    The counters (raw additions and deletions, deletions applied, kept or not
    found, fallbacks to the full database, forward and emitted steps, bytes and
    meter visits) describe the producer's work; they are not a checked result.
    """
    trimmed = _trim_option(method, trim)
    meter = kernel.Meter(kernel.Limits() if limits is None else limits, absolute_deadline)
    if method == 'scan':
        proof = _elaborate_scan(cnf, drup, meter)
        report = {'method': 'scan', 'trimmed': False, 'emitted_steps': proof.count('\n')}
    else:
        proof, report = _elaborate_watched(cnf, drup, meter, trimmed)
    # ``Meter.tick`` reads the clock only every 256 visits: read it once the proof is built so a
    # deadline that passed since the last amortized read is never returned as a proof.
    meter.check_time()
    report.update(lrat=proof, bytes=len(proof), visits=meter.visits)
    return report


def elaborate_drup(cnf: str, drup: list[str], *, limits: kernel.Limits | None = None,
                   absolute_deadline: float | None = None, method: str = DEFAULT_METHOD,
                   trim: bool | None = None) -> str:
    """Propose a standard positive-hint LRAT trace; caller must check it independently.

    ``method`` is ``'watched'`` (default) or ``'scan'`` (the previous algorithm,
    byte-identical output). ``trim`` defaults to True for ``'watched'`` and is
    refused for ``'scan'``.
    """
    return elaborate_drup_report(cnf, drup, limits=limits, absolute_deadline=absolute_deadline,
                                 method=method, trim=trim)['lrat']


def _new_solver():
    from symq.errors import SatUnavailable

    try:
        from pysat.solvers import Glucose4
    except ImportError as error:
        raise SatUnavailable('python-sat is needed only for proof generation') from error
    return Glucose4(with_proof=True)


def prove_cnf(cnf: str, *, budget=None, limits: kernel.Limits | None = None,
              method: str = DEFAULT_METHOD) -> dict:
    """Solve a fresh formula with ALL assumptions already present as CNF clauses.

    UNSAT is not exposed as success until LRAT checking succeeds. No incremental
    assumption proof, stale learned clauses or unlogged preprocessing is accepted.
    Proof preparation, solve, extraction, conversion, checking and cleanup share
    the caller deadline. Size/time limits are cooperative, not an OS memory cap.
    ``method`` selects the untrusted elaborator (see :func:`elaborate_drup`);
    the kernel check is the same for both.
    """
    from symq.errors import InternalInconsistency, ResourceLimitExceeded, SatUnavailable
    from symq.resources import Budget, Guard, intersect_budgets

    _trim_option(method, None)
    bounds = kernel.Limits() if limits is None else limits
    if type(bounds) is not kernel.Limits:
        raise TypeError('exact Limits required')
    bounds.validate()
    if budget is not None and type(budget) is not Budget:
        raise TypeError('Budget or None required')
    guard = Guard(intersect_budgets(Budget(max_seconds=bounds.max_seconds), budget or Budget()))
    if guard.budget.max_nodes is not None or guard.budget.max_bytes is not None:
        raise ValueError('node/byte session limits unsupported; use explicit proof Limits')
    meter = kernel.Meter(bounds, guard.deadline)
    result = {'status': 'inconclusive', 'independent_unsat_checked': False}
    solver = timer = None
    started = time.perf_counter()
    try:
        variables, clauses = kernel.parse_dimacs(cnf, meter)
        guard.check_terms(sum(len(c) + 1 for c in clauses))
        digest = hashlib.sha256(cnf.encode('ascii')).hexdigest()
        solver = _new_solver()
        for clause in clauses:
            guard.check_time()
            solver.add_clause(clause)
        guard.check_time()
        solver.clear_interrupt()
        remaining = guard.deadline - time.perf_counter()
        if remaining <= 0:
            raise kernel.ProofLimit('SAT deadline')
        timer = Timer(remaining, solver.interrupt)
        timer.daemon = True
        timer.start()
        answer = solver.solve_limited(expect_interrupt=True)
        guard.check_time()
        if answer is True:
            raw = solver.get_model()
            if type(raw) is not list:
                raise InternalInconsistency('SAT answer without model')
            assignment = {}
            for literal in raw:
                meter.tick()
                if type(literal) is not int or literal == 0 or abs(literal) > variables:
                    raise InternalInconsistency('invalid SAT model literal')
                if abs(literal) in assignment and assignment[abs(literal)] != (literal > 0):
                    raise InternalInconsistency('conflicting SAT model')
                assignment[abs(literal)] = literal > 0
            for clause in clauses:
                meter.tick(len(clause) + 1)
                if not any(assignment.get(abs(lit), False) == (lit > 0) for lit in clause):
                    raise InternalInconsistency('SAT model fails literal formula replay')
            result.update(status='satisfiable', model=sorted((v if b else -v) for v, b in assignment.items()),
                          cnf_sha256=digest)
        elif answer is False:
            raw_proof = solver.get_proof()
            guard.check_time()
            if raw_proof is None:
                raise NonRupProof('UNSAT without a proof log')
            proof = elaborate_drup(cnf, raw_proof, limits=bounds, absolute_deadline=guard.deadline,
                                   method=method)
            guard.check_terms(sum(len(c) + 1 for c in clauses) + len(proof.split()))
            checked = kernel.check_lrat(cnf, proof, expected_cnf_sha256=digest,
                                        limits=bounds, absolute_deadline=guard.deadline)
            if checked['status'] == 'inconclusive':
                raise kernel.ProofLimit(checked.get('reason', 'proof check incomplete'))
            if checked['status'] != 'verified_unsat' or not checked['verified_unsat']:
                raise NonRupProof('independent kernel rejected the elaborated proof')
            result.update(status='proof_checked', lrat=proof, cnf_sha256=digest,
                          lrat_sha256=checked['lrat_sha256'], independent_unsat_checked=True,
                          proof_steps=checked['steps'], kernel_visits=checked['visits'],
                          elaboration_method=method)
        else:
            result.update(reason='SAT returned unknown or was interrupted')
    except (kernel.ProofLimit, ResourceLimitExceeded) as error:
        result = {'status': 'inconclusive', 'reason': str(error), 'independent_unsat_checked': False}
    except (kernel.InvalidProof, NonRupProof) as error:
        result = {'status': 'proof_rejected', 'reason': str(error), 'independent_unsat_checked': False}
    except SatUnavailable as error:
        result = {'status': 'unsupported', 'reason': str(error), 'independent_unsat_checked': False}
    finally:
        if timer is not None:
            timer.cancel()
            timer.join()
        if solver is not None:
            solver.delete()
    try:
        guard.check_time()
        meter.tick()
        meter.check_time()
    except (kernel.ProofLimit, ResourceLimitExceeded) as error:
        result = {'status': 'inconclusive', 'reason': str(error), 'independent_unsat_checked': False}
    result['seconds'] = time.perf_counter() - started
    return result
