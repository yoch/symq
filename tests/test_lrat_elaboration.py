"""Watched-literal DRUP-to-LRAT elaboration against the previous scan elaborator.

Both elaborators are untrusted producers. Every trace they emit here must be accepted by the
unchanged ``lrat_rup`` kernel; ``method='scan'`` must stay byte-identical to the frozen copy in
``tests/testkit/legacy_lrat_export.py``; and the two methods must accept and refuse exactly the
same raw traces. Mutated elaborators show that these checks catch a broken producer.
"""
from __future__ import annotations

import hashlib
import random

import pytest

from symq.labs import lrat_export as producer
from symq.labs import lrat_lean
from symq.labs import lrat_rup as kernel
from tests.test_lrat_rup import dimacs, resolution_trace, satisfying
from tests.testkit import legacy_lrat_export as legacy

WIDE = kernel.Limits(max_seconds=300.0, max_visits=500_000_000, max_bytes=50_000_000)
VARIANTS = {
    'scan': {'method': 'scan'},
    'watched_untrimmed': {'method': 'watched', 'trim': False},
    'watched': {'method': 'watched'},
}
SQUARE = dimacs(2, [(1, 2), (-1, 2), (1, -2), (-1, -2)])
# Two unrelated variables: a lemma about them is never needed for the contradiction.
REDUNDANT = dimacs(4, [(1, 2), (-1, 2), (1, -2), (-1, -2), (3, 4), (-3, 4)])
# Lemma (1) is RUP through clauses 1 and 2, or through clauses 3 and 4.
ALTERNATIVES = dimacs(4, [(1, 3), (1, -3), (1, 4), (1, -4), (-1, 2), (-1, -2)])


def pin(text):
    return hashlib.sha256(text.encode('ascii')).hexdigest()


def kernel_check(cnf, proof):
    return kernel.check_lrat(cnf, proof, expected_cnf_sha256=pin(cnf), limits=WIDE)


def steps_of(proof):
    """(identifier, clause, hints) per line, parsed independently of both producers."""
    rows = []
    for line in proof.splitlines():
        tokens = [int(word) for word in line.split()]
        stop = tokens.index(0)
        rows.append((tokens[0], tuple(tokens[1:stop]), tokens[stop + 1:-1]))
    return rows


def assert_trimmed_structure(cnf, proof):
    """Contiguous identifiers after the input, and no lemma that no later step uses."""
    clauses = int(cnf.split('\n', 1)[0].split()[3])
    rows = steps_of(proof)
    assert [row[0] for row in rows] == list(range(clauses + 1, clauses + 1 + len(rows)))
    used = {hint for row in rows for hint in row[2]}
    assert all(row[0] in used for row in rows[:-1])
    assert rows[-1][1] == ()


def elaborations(cnf, drup):
    """Every elaborator on one trace. Raises AssertionError unless all pass the kernel."""
    reports = {}
    for name, options in VARIANTS.items():
        report = producer.elaborate_drup_report(cnf, drup, limits=WIDE, **options)
        result = kernel_check(cnf, report['lrat'])
        assert result['status'] == 'verified_unsat', (name, result)
        assert result['steps'] == report['emitted_steps'], name
        reports[name] = report
    assert reports['scan']['lrat'] == legacy.elaborate_drup(cnf, drup, limits=WIDE)
    untrimmed, trimmed = reports['watched_untrimmed'], reports['watched']
    assert untrimmed['emitted_steps'] == reports['scan']['emitted_steps']
    assert untrimmed['emitted_steps'] == untrimmed['forward_steps'] == trimmed['forward_steps']
    assert trimmed['emitted_steps'] <= untrimmed['emitted_steps']
    assert_trimmed_structure(cnf, trimmed['lrat'])
    return reports


def outcome(cnf, drup, **options):
    try:
        report = producer.elaborate_drup_report(cnf, drup, limits=WIDE, **options)
    except (producer.NonRupProof, kernel.InvalidProof, kernel.ProofLimit) as error:
        return type(error).__name__, str(error)
    return 'ok', report


def clause_text(clause):
    return ' '.join(map(str, (*clause, 0)))


def random_clause(rng, n, low=1):
    variables = rng.sample(range(1, n + 1), rng.randint(min(low, n), min(3, n)))
    return tuple(v if rng.random() < .5 else -v for v in variables)


# --------------------------------------------------------------------------- hand-written traces

def test_redundant_lemma_is_trimmed_and_renumbered():
    trace = ['4 0', '2 0', '0']
    reports = elaborations(REDUNDANT, trace)
    assert reports['watched_untrimmed']['lrat'] == '7 4 0 5 6 0\n8 2 0 1 2 0\n9 0 8 3 4 0\n'
    assert reports['watched']['lrat'] == '7 2 0 1 2 0\n8 0 7 3 4 0\n'
    assert (reports['watched']['forward_steps'], reports['watched']['emitted_steps']) == (3, 2)
    # Lean's LRAT profile needs contiguous identifiers; the trimmed trace keeps them.
    assert lrat_lean.emit_lean(REDUNDANT, reports['watched']['lrat'],
                               expected_cnf_sha256=pin(REDUNDANT))['status'] == 'emitted'


def test_applied_deletion_stops_a_clause_from_being_a_candidate():
    plain = elaborations(ALTERNATIVES, ['1 0', '0'])
    assert steps_of(plain['watched_untrimmed']['lrat'])[0][2] == [1, 2]
    deleted = elaborations(ALTERNATIVES, ['d 1 3 0', '1 0', '0'])
    assert steps_of(deleted['watched']['lrat'])[0][2] == [3, 4]
    assert deleted['watched']['applied_deletions'] == 1 and deleted['watched']['fallbacks'] == 0
    # The scan reference ignores deletions and still cites the deleted clause.
    assert steps_of(deleted['scan']['lrat'])[0][2] == [1, 2]


def test_lemma_valid_only_before_a_deletion_falls_back_to_the_full_database():
    # (2) is RUP only with the deleted (1 2): not DRUP-valid, but RUP without deletions.
    reports = elaborations(SQUARE, ['d 1 2 0', '2 0', '0'])
    assert reports['watched']['fallbacks'] == 1 and reports['watched']['restored_clauses'] == 1
    assert 1 in steps_of(reports['watched']['lrat'])[0][2]
    # Both alternatives deleted: one fallback restores both, later deletions apply again.
    trace = ['d 1 3 0', 'd 1 4 0', '1 0', 'd 1 -3 0', '0']
    reports = elaborations(ALTERNATIVES, trace)
    assert reports['watched']['fallbacks'] == 1 and reports['watched']['restored_clauses'] == 2
    assert reports['watched']['applied_deletions'] == 3


def test_deletions_of_top_level_reasons_are_kept_and_unknown_deletions_counted():
    cnf = dimacs(3, [(1,), (-1, 2), (-1, -2)])  # unit propagation alone refutes it
    trace = ['d 1 0', 'd 2 -1 0', 'd -2 -1 0', 'd 3 0']
    reports = elaborations(cnf, trace)
    report = reports['watched']
    assert (report['kept_deletions'], report['missing_deletions'], report['applied_deletions']) \
        == (3, 1, 0)
    assert report['lrat'] == '4 0 1 2 3 0\n'


def test_lemma_true_at_top_level_uses_its_earliest_reason():
    # Level 0 is 1, 2, 3 in that order; the lemma (3 2) holds there twice.
    cnf = dimacs(3, [(1,), (-1, 2), (-2, 3), (-3,)])
    reports = elaborations(cnf, ['3 2 0', '0'])
    assert reports['watched_untrimmed']['lrat'] == '5 3 2 0 1 2 0\n6 0 1 2 3 4 0\n'
    # The reason of the later literal is falsified before its own position: a producer that
    # picked it would emit a chain the kernel refuses. This is why the earliest one is used.
    search = producer._Propagator(3, kernel.Meter(WIDE))
    for clause in kernel.parse_dimacs(cnf, kernel.Meter(WIDE))[1]:
        search.add(clause)
    late = search._analyze(search.reason[3], {-3, -2})
    assert late == [1, 2, 3]
    bad = kernel_check(cnf, '5 3 2 0 1 2 3 0\n6 0 1 2 3 4 0\n')
    assert bad['status'] == 'invalid' and bad['reason'] == 'hints after the conflict'


def test_top_level_conflict_and_lemmas_after_it():
    cnf = dimacs(3, [(1,), (-1, 2), (-2,)])
    reports = elaborations(cnf, ['3 0', '-3 1 0', '0'])
    assert reports['watched']['lrat'] == '4 0 1 2 3 0\n'
    assert reports['watched']['emitted_steps'] == 1 and reports['watched']['forward_steps'] == 3


def test_empty_traces_need_an_explicit_conflict():
    for cnf in (dimacs(1, [(1,), (-1,)]), 'p cnf 1 1\n0\n', 'p cnf 0 1\n0\n'):
        elaborations(cnf, [])
    assert producer.elaborate_drup(dimacs(1, [(1,), (-1,)]), []) == '3 0 1 2 0\n'
    assert producer.elaborate_drup('p cnf 1 1\n0\n', []) == '2 0 1 0\n'
    for method in ('scan', 'watched'):
        with pytest.raises(producer.NonRupProof, match='does not derive the empty clause'):
            producer.elaborate_drup(dimacs(1, [(1,)]), [], method=method)


@pytest.mark.parametrize('method', ['scan', 'watched'])
def test_refusals_are_kept(method):
    cases = [
        (dimacs(1, [(1,)]), ['-1 0', '0'], producer.NonRupProof, 'not RUP'),
        (dimacs(2, [(1, 2)]), ['1 0', '0'], producer.NonRupProof, 'not RUP'),  # RAT, not RUP
        (SQUARE, ['2 0', '0', '1 0'], producer.NonRupProof, 'after final contradiction'),
        (SQUARE, [''], producer.NonRupProof, 'empty raw trace instruction'),
        (SQUARE, ['1 2'], producer.NonRupProof, 'malformed'),
        (SQUARE, ['d'], producer.NonRupProof, 'malformed'),
        (SQUARE, ['1 0 2 0'], producer.NonRupProof, 'malformed'),
        (SQUARE, ('0',), producer.NonRupProof, 'exact list'),
        (SQUARE, ['1 1 0'], kernel.InvalidProof, 'duplicate'),
        (SQUARE, ['3 0'], kernel.InvalidProof, 'variable range'),
        (SQUARE, [b'0'], kernel.InvalidProof, 'ASCII'),
        (SQUARE, ['+1 0'], kernel.InvalidProof, 'noncanonical'),
    ]
    for cnf, trace, error, message in cases:
        with pytest.raises(error, match=message):
            producer.elaborate_drup(cnf, trace, method=method)
    # A deletion after the final contradiction is harmless, as before.
    assert kernel_check(SQUARE, producer.elaborate_drup(SQUARE, ['2 0', '0', 'd 2 0'],
                                                        method=method))['verified_unsat']


def test_method_and_trim_options_are_exact():
    for method in ('Scan', 'drat-trim', None, 1):
        with pytest.raises(ValueError):
            producer.elaborate_drup(SQUARE, ['0'], method=method)
    with pytest.raises(ValueError):
        producer.elaborate_drup(SQUARE, ['2 0', '0'], method='scan', trim=True)
    with pytest.raises(TypeError):
        producer.elaborate_drup(SQUARE, ['2 0', '0'], trim=1)
    assert producer.DEFAULT_METHOD == 'watched' and set(producer.METHODS) == {'watched', 'scan'}
    with pytest.raises(ValueError):
        producer.prove_cnf(SQUARE, method='bogus')


# ------------------------------------------------------------------ differential, no SAT solver

def resolution_drup(rng, count, *, units=True):
    """Independent refutations (binary resolution) of random 4-variable formulas.

    Yields the formula, the refutation as DRUP lines and, per line, the two resolved parents.
    Without ``units``, every input clause has two or three literals, so unit propagation
    alone does not refute the formula before the first lemma.
    """
    found = 0
    while found < count:
        if units:
            clauses = [tuple((i + 1) * rng.choice((-1, 1)) for i in range(4) if rng.randrange(2))
                       for _ in range(rng.randrange(2, 14))]
        else:
            clauses = [random_clause(rng, 4, low=2) for _ in range(rng.randrange(8, 15))]
        resolution = resolution_trace(clauses)
        if resolution is None:
            continue
        found += 1
        rows = steps_of(resolution)
        yield clauses, [clause_text(clause) for _, clause, _ in rows], [h for *_, h in rows]


def test_resolution_traces_differential():
    for units in (True, False):
        for clauses, drup, _ in resolution_drup(random.Random(1129), 60, units=units):
            elaborations(dimacs(4, clauses), drup)


def test_resolution_traces_with_deleted_parents():
    # Deleting a parent of the next resolvent can make that addition RUP only on the full,
    # never-deleting database: the watched method must then fall back, not refuse.
    rng = random.Random(2911)
    applied = fallbacks = 0
    for clauses, drup, parents in resolution_drup(rng, 120, units=False):
        texts = [clause_text(clause) for clause in clauses] + drup
        trace = []
        for line, pair in zip(drup, parents):
            if rng.random() < .5:
                trace.append('d ' + texts[rng.choice(pair) - 1])
            trace.append(line)
        reports = elaborations(dimacs(4, clauses), trace)
        applied += reports['watched']['applied_deletions']
        fallbacks += reports['watched']['fallbacks']
    assert applied > 50 and fallbacks > 5


def test_both_methods_accept_and_refuse_the_same_hostile_traces():
    rng = random.Random(20261129)
    accepted = refused = 0
    for _ in range(400):
        n = rng.randint(1, 5)
        clauses = [random_clause(rng, n) for _ in range(rng.randint(1, 3 * n + 3))]
        pool = list(clauses)
        trace = []
        for _ in range(rng.randint(0, 10)):
            draw = rng.random()
            if draw < .25:
                trace.append('d ' + clause_text(rng.choice(pool)))
            elif draw < .3:
                trace.append('d ' + clause_text(random_clause(rng, n)))
            elif draw < .65 and len(pool) > 1:
                left, right = rng.sample(pool, 2)
                pivots = [lit for lit in left if -lit in right]
                if len(pivots) != 1:
                    continue
                resolvent = tuple(dict.fromkeys(
                    [lit for lit in left if lit != pivots[0]]
                    + [lit for lit in right if lit != -pivots[0]]))
                trace.append(clause_text(resolvent))
                pool.append(resolvent)
            elif draw < .95:
                lemma = random_clause(rng, n, low=0)
                trace.append(clause_text(lemma))
                pool.append(lemma)
            else:
                trace.append('0')
        if rng.random() < .6:
            trace.append('0')
        cnf = dimacs(n, clauses)
        results = {name: outcome(cnf, trace, **options) for name, options in VARIANTS.items()}
        kinds = {name: (value[0], value[1] if value[0] != 'ok' else None)
                 for name, value in results.items()}
        assert len(set(kinds.values())) == 1, (cnf, trace, kinds)
        try:
            expected = legacy.elaborate_drup(cnf, trace, limits=WIDE)
        except (producer.NonRupProof, kernel.InvalidProof) as error:
            assert kinds['scan'] == (type(error).__name__, str(error))
            refused += 1
            continue
        assert results['scan'][1]['lrat'] == expected
        for name, (_, report) in results.items():
            assert kernel_check(cnf, report['lrat'])['verified_unsat'], name
        assert not satisfying(n, clauses)
        assert_trimmed_structure(cnf, results['watched'][1]['lrat'])
        accepted += 1
    assert accepted > 60 and refused > 60


# ------------------------------------------------------------- differential on Glucose DRUP logs

def glucose_drup(cnf):
    from pysat.solvers import Glucose4

    _, clauses = kernel.parse_dimacs(cnf, kernel.Meter(WIDE))
    solver = Glucose4(with_proof=True)
    try:
        for clause in clauses:
            solver.add_clause(clause)
        if solver.solve() is not False:
            return None
        return solver.get_proof()
    finally:
        solver.delete()


def unsat_corpus():
    from pysat.examples.genhard import PHP

    from symq.generators import equivalent_variant, random_circuit
    from symq.generators.arithmetic import cuccaro_adder
    from symq.labs.miter_cnf import export_classical_miter_cnf

    corpus = []
    for holes in (2, 3, 4):
        formula = PHP(nof_holes=holes)
        corpus.append((f'php{holes}', dimacs(formula.nv, formula.clauses)))
    rng = random.Random(3)
    while sum(name.startswith('3sat') for name, _ in corpus) < 12:
        n = rng.randint(30, 40)  # clause/variable ratio 5.5, above the 3-SAT threshold
        clauses = [random_clause(rng, n, low=3) for _ in range(round(5.5 * n))]
        corpus.append((f'3sat{len(corpus)}', dimacs(n, clauses)))
        if glucose_drup(corpus[-1][1]) is None:
            corpus.pop()
    for n in (2, 3, 4):
        adder = cuccaro_adder(n)
        variant = equivalent_variant(adder, random.Random(n), steps=12)
        corpus.append((f'adder{n}', export_classical_miter_cnf(adder, variant).dimacs))
    for width in (4, 5, 6):
        rng = random.Random(width)
        circuit = random_circuit(width, 3 * width, rng)
        variant = equivalent_variant(circuit, rng, steps=12)
        corpus.append((f'mcx{width}', export_classical_miter_cnf(circuit, variant).dimacs))
    return corpus


@pytest.mark.sat
def test_glucose_traces_differential():
    totals = {'untrimmed': 0, 'trimmed': 0, 'scan_visits': 0, 'watched_visits': 0}
    kinds = set()
    for name, cnf in unsat_corpus():
        drup = glucose_drup(cnf)
        assert drup is not None, name
        reports = elaborations(cnf, drup)
        totals['untrimmed'] += reports['watched_untrimmed']['emitted_steps']
        totals['trimmed'] += reports['watched']['emitted_steps']
        totals['scan_visits'] += reports['scan']['visits']
        totals['watched_visits'] += reports['watched']['visits']
        kinds.add(name.rstrip('0123456789'))
    assert kinds == {'php', '3sat', 'adder', 'mcx'}
    assert totals['trimmed'] < totals['untrimmed']
    assert totals['watched_visits'] < totals['scan_visits']


@pytest.mark.sat
def test_prove_cnf_with_each_method():
    from pysat.examples.genhard import PHP

    formula = PHP(nof_holes=3)
    cnf = dimacs(formula.nv, formula.clauses)
    for method in ('scan', 'watched'):
        result = producer.prove_cnf(cnf, method=method)
        assert result['status'] == 'proof_checked', result
        assert result['elaboration_method'] == method
        assert kernel_check(cnf, result['lrat'])['verified_unsat']
    assert producer.prove_cnf(cnf)['elaboration_method'] == 'watched'


# ------------------------------------------------------------------------------------- mutation

def _drop_first(hints):
    return hints[1:] if len(hints) > 1 else hints


def _reverse_reasons(hints):
    return hints[-2::-1] + hints[-1:]


def _drop_conflict(hints):
    return hints[:-1] if len(hints) > 1 else hints


MUTANT_CHAINS = {'drop_first': _drop_first, 'reverse_reasons': _reverse_reasons,
                 'drop_conflict': _drop_conflict}


def _unmapped_render(initial, steps, trim, meter):
    """Renumbers the kept steps but forgets to renumber the hints that cite them."""
    keep = [False] * len(steps)
    keep[-1] = True
    for index in range(len(steps) - 1, -1, -1):
        if keep[index]:
            for hint in steps[index][1]:
                if hint > initial:
                    keep[hint - initial - 1] = True
    lines, identifier = [], initial
    for index, (clause, hints) in enumerate(steps):
        if keep[index]:
            identifier += 1
            lines.append(' '.join(map(str, (identifier, *clause, 0, *hints, 0))) + '\n')
    return ''.join(lines), identifier - initial


def _gapped_render(initial, steps, trim, meter):
    """Drops unreachable lemmas but keeps the forward identifiers, leaving gaps."""
    keep = [False] * len(steps)
    keep[-1] = True
    for index in range(len(steps) - 1, -1, -1):
        if keep[index]:
            for hint in steps[index][1]:
                if hint > initial:
                    keep[hint - initial - 1] = True
    lines = [' '.join(map(str, (initial + 1 + index, *clause, 0, *hints, 0))) + '\n'
             for index, (clause, hints) in enumerate(steps) if keep[index]]
    return ''.join(lines), len(lines)


@pytest.mark.parametrize('mutant', sorted(MUTANT_CHAINS))
def test_mutated_hint_chains_are_rejected_and_caught(monkeypatch, mutant):
    original = producer._Propagator._analyze

    def mutated(self, conflict, assumed):
        return MUTANT_CHAINS[mutant](original(self, conflict, assumed))

    monkeypatch.setattr(producer._Propagator, '_analyze', mutated)
    rejected = 0
    for cnf, trace in ((SQUARE, ['2 0', '0']), (REDUNDANT, ['4 0', '2 0', '0']),
                       (ALTERNATIVES, ['1 0', '0']), (dimacs(3, [(1,), (-1, 2), (-2, 3), (-3,)]),
                                                      ['3 2 0', '0'])):
        proof = producer.elaborate_drup(cnf, trace)
        if kernel_check(cnf, proof)['status'] == 'invalid':
            rejected += 1
            with pytest.raises(AssertionError):
                elaborations(cnf, trace)
    assert rejected >= 3


@pytest.mark.sat
def test_mutated_elaborator_never_yields_a_checked_proof(monkeypatch):
    from pysat.examples.genhard import PHP

    original = producer._Propagator._analyze
    monkeypatch.setattr(producer._Propagator, '_analyze',
                        lambda self, conflict, assumed: _drop_first(original(self, conflict,
                                                                             assumed)))
    formula = PHP(nof_holes=3)
    cnf = dimacs(formula.nv, formula.clauses)
    result = producer.prove_cnf(cnf)
    assert result['status'] == 'proof_rejected' and not result['independent_unsat_checked']
    assert 'lrat' not in result
    assert producer.prove_cnf(cnf, method='scan')['status'] == 'proof_checked'


def test_mutated_renumbering_is_rejected(monkeypatch):
    trace = ['4 0', '2 0', '0']
    monkeypatch.setattr(producer, '_render', _unmapped_render)
    proof = producer.elaborate_drup(REDUNDANT, trace)
    assert proof == '7 2 0 1 2 0\n8 0 8 3 4 0\n'
    assert kernel_check(REDUNDANT, proof)['status'] == 'invalid'
    with pytest.raises(AssertionError):
        elaborations(REDUNDANT, trace)
    # Gaps pass this kernel (identifiers only need to increase) but not the contiguous Lean
    # profile, and the structural check of every trimmed trace above refuses them.
    monkeypatch.setattr(producer, '_render', _gapped_render)
    gapped = producer.elaborate_drup(REDUNDANT, trace)
    assert gapped == '8 2 0 1 2 0\n9 0 8 3 4 0\n'
    assert kernel_check(REDUNDANT, gapped)['verified_unsat']
    assert lrat_lean.emit_lean(REDUNDANT, gapped,
                               expected_cnf_sha256=pin(REDUNDANT))['status'] == 'invalid'
    with pytest.raises(AssertionError):
        elaborations(REDUNDANT, trace)


# --------------------------------------------------------------------------------------- limits

PHP_TRACE = (dimacs(6, [(1, 2), (3, 4), (5, 6), (-1, -3), (-1, -5), (-3, -5), (-2, -4),
                        (-2, -6), (-4, -6)]),
             ['-1 -4 0', '-1 0', '-2 0', '0'])


def test_php_trace_elaborates():
    elaborations(*PHP_TRACE)


@pytest.mark.parametrize('method', ['scan', 'watched'])
def test_limits_raise_and_never_return_a_proof(method):
    cnf, trace = PHP_TRACE
    visits = producer.elaborate_drup_report(cnf, trace, method=method)['visits']
    assert producer.elaborate_drup_report(
        cnf, trace, method=method, limits=kernel.Limits(max_visits=visits))['visits'] == visits
    tiny = {'literal/token visit limit': kernel.Limits(max_visits=visits - 1),
            'raw trace step limit': kernel.Limits(max_steps=len(trace) - 1),
            'elaborated proof size limit': kernel.Limits(max_clauses=9),
            'raw trace byte limit': kernel.Limits(max_bytes=len(cnf) + 4)}
    for message, limits in tiny.items():
        # Whitespace is legal DRUP; padding makes the raw trace longer than the formula.
        padded = [line + ' ' * 40 for line in trace] if 'byte' in message else trace
        with pytest.raises(kernel.ProofLimit, match=message):
            producer.elaborate_drup(cnf, padded, method=method, limits=limits)
    with pytest.raises(kernel.ProofLimit):
        producer.elaborate_drup(cnf, trace, method=method, limits=kernel.Limits(max_visits=5))
    with pytest.raises(kernel.ProofLimit, match='deadline'):
        producer.elaborate_drup(cnf, trace, method=method, absolute_deadline=-1.0)


def test_output_size_limit_applies_to_the_emitted_trace():
    checked = 0
    for clauses, trace, _ in resolution_drup(random.Random(77), 40):
        cnf = dimacs(4, clauses)
        # Below this, parsing the formula or reading the raw trace fails first.
        floor = max(len(cnf), sum(map(len, trace)))
        for options in VARIANTS.values():
            size = producer.elaborate_drup_report(cnf, trace, **options)['bytes']
            if size <= floor:
                continue
            producer.elaborate_drup(cnf, trace, limits=kernel.Limits(max_bytes=size), **options)
            with pytest.raises(kernel.ProofLimit, match='size limit'):
                producer.elaborate_drup(cnf, trace, limits=kernel.Limits(max_bytes=size - 1),
                                        **options)
            checked += 1
    assert checked > 10


def test_injected_expiry_inside_watched_propagation(monkeypatch):
    cnf, trace = PHP_TRACE
    real_tick = kernel.Meter.tick
    seen = []

    def expire(self, count=1):
        seen.append(count)
        if len(seen) > 40:
            raise kernel.ProofLimit('injected expiry')
        real_tick(self, count)

    monkeypatch.setattr(kernel.Meter, 'tick', expire)
    with pytest.raises(kernel.ProofLimit, match='injected expiry'):
        producer.elaborate_drup(cnf, trace)


@pytest.mark.sat
def test_prove_cnf_limits_are_inconclusive():
    from pysat.examples.genhard import PHP

    formula = PHP(nof_holes=4)
    cnf = dimacs(formula.nv, formula.clauses)
    for method in ('scan', 'watched'):
        result = producer.prove_cnf(cnf, method=method, limits=kernel.Limits(max_visits=2_000))
        assert result['status'] == 'inconclusive' and 'lrat' not in result, result
        assert not result['independent_unsat_checked']


def test_the_recorded_run_and_its_published_page_agree():
    import hashlib
    import json
    from pathlib import Path

    from benchmarks import lrat_elaboration

    evidence = Path(__file__).resolve().parents[1] / "docs" / "evidence"
    record_path = evidence / "data" / "2026-11-30-lrat-elaboration" / "lrat-elaboration.json"
    sums = dict(reversed(line.split()) for line in
                (record_path.parent / "SHA256SUMS").read_text("utf-8").splitlines() if line)
    assert hashlib.sha256(record_path.read_bytes()).hexdigest() == sums[record_path.name]
    record = lrat_elaboration.load_record(record_path)
    text = json.dumps(record)
    assert '": "/' not in text and "/home/" not in text and "/tmp/" not in text
    assert record["software"]["git_dirty"] is False and record["repetitions"] == 15
    assert not record["failures"] and not record["not_ok"]
    page = (evidence / "2026-11-30-lrat-elaboration.md").read_text("utf-8")

    def block(name):
        start = f"<!-- lrat-elaboration:{name} -->\n"
        return page.split(start, 1)[1].split(f"<!-- /lrat-elaboration:{name} -->", 1)[0].strip()

    assert block("summary") == lrat_elaboration.evidence(record).strip()
    assert block("table") == lrat_elaboration.table(record).strip()
    assert block("summary").endswith("met.") and "not met" not in block("summary")


def test_the_report_survives_failed_trials_and_reads_the_rule_as_not_met():
    import json
    from pathlib import Path

    from benchmarks import lrat_elaboration

    path = (Path(__file__).resolve().parents[1] / "docs" / "evidence" / "data"
            / "2026-11-30-lrat-elaboration" / "lrat-elaboration.json")
    record = json.loads(path.read_text("utf-8"))
    record["trials"].append({"case": "adder16", "method": "scan", "repetition": 99,
                             "status": "inconclusive", "reason": "deadline"})
    for row in record["summary"]:
        if row["case"] == "adder16" and row["method"] == "watched":
            row.pop("paired_ratio_to_scan", None)
    text = lrat_elaboration.evidence(record)
    assert "not met" in text and "without a complete pair" in text
    assert lrat_elaboration.table(record)
