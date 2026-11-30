"""Portable proofs for the streaming Kraus SAT route: agreement, solver-free checks, tampering."""
from __future__ import annotations

import copy
import hashlib
import json
import random
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import pytest

from benchmarks.anchored_kraus import chain, contract, operation, program
from benchmarks.anchored_stream import dense_case
from symq.errors import InternalInconsistency, ResourceLimitExceeded, SatUnavailable
from symq.labs import kraus_graph, lrat_export, lrat_rup, stream_proof_bundle
from symq.labs.anchored_stream import verify_stream
from symq.labs.stream_proof_bundle import (
    check_stream_proof,
    describe_stream_obligation,
    export_stream_proof,
)
from symq.resources import Budget, Guard, VerificationSession
from tests.testkit.kraus_loader_cases import gen, ideal, truth


def mixed_case(n=4, drop=None):
    """One UNSAT query of each obligation, none of them reduced by the graph's simplifications.

    The same conjunction is computed in two control orders (hash-consing keeps both nodes):
    on a measured ancilla (``record``), as a sign (``phase``) and on a clean output
    (``output``). ``drop`` omits the second half of one pair, which makes that query SAT.
    """
    controls = tuple(2 * i + 1 for i in range(n))
    first, second = 2 * n + 1, 2 * n + 2
    ops = [operation('cx', 2 * i, 2 * i + 1) for i in range(n)]
    parts = {
        'record': [operation('mcx', *controls, first),
                   operation('mcx', *reversed(controls), first)],
        'measure': [operation('measure_z', first, slot='b0')],
        'phase': [operation('ccz', *controls[:3]), operation('ccz', *reversed(controls[:3]))],
        'output': [operation('mcx', *controls[1:], second),
                   operation('mcx', *reversed(controls[1:]), second)],
    }
    for name, block in parts.items():
        ops += block[:-1] if name == drop else block
    ops += [operation('cx', 2 * i, 2 * i + 1) for i in reversed(range(n))]
    return program(2 * n + 1, 2, ops), contract(
        2 * n + 3, address=(0,), target=(2 * n,), clean=(first, second),
        borrowed=tuple(range(1, 2 * n)), table=(0, 0))


def pins_of(src, spec):
    pins = describe_stream_obligation(src, spec)
    assert pins['status'] == 'ready' and pins['proved'] is False
    return pins


def consume(src, spec, bundle, pins, **kwargs):
    return check_stream_proof(src, spec, bundle, expected_source_sha256=pins['source_sha256'],
                              expected_contract_sha256=pins['contract_sha256'], **kwargs)


def forbid_solvers(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('the portable consumer must not invoke a SAT solver or producer')

    monkeypatch.setattr(lrat_export, '_new_solver', forbidden)
    monkeypatch.setattr(lrat_export, 'prove_cnf', forbidden)
    monkeypatch.setattr(lrat_export, 'elaborate_drup', forbidden)
    monkeypatch.setattr(kraus_graph, '_new_solver', forbidden)
    monkeypatch.setattr(kraus_graph.Graph, 'witness', forbidden)


@pytest.fixture(scope='module')
def mixed():
    src, spec = mixed_case()
    exported = export_stream_proof(src, spec)
    assert exported['status'] == 'proved', exported
    return src, spec, exported


@pytest.mark.sat
def test_independent_cohort_agrees_with_verify_stream_and_the_matrix_oracle(monkeypatch):
    rng = random.Random(16400)
    positives, proved_queries, structural_only, bundles = 0, 0, 0, []
    for _ in range(40):
        src, spec = gen(rng)
        holds, images, xs = truth(src, spec)
        streamed = verify_stream(src, spec, backend='sat')
        exported = export_stream_proof(src, spec)
        assert (streamed['status'] == 'equivalent') == holds
        pins = pins_of(src, spec)
        for key in ('source_sha256', 'contract_sha256'):
            assert exported[key] == streamed[key] == pins[key]
        if holds:
            positives += 1
            assert exported['status'] == 'proved', exported
            assert exported['independent_unsat_checked']
            assert exported['queries'] == (exported['structural_queries']
                                           + exported['proved_queries'])
            proved_queries += exported['proved_queries']
            structural_only += exported['proved_queries'] == 0
            bundles.append((src, spec, exported))
            continue
        assert exported['status'] == 'not_proved' and exported['bundle'] is None, exported
        # Each query's satisfiability is semantic, so the first refuted query is the same one.
        assert exported['obligation'] == streamed['obligation']
        for key in ('operation_index', 'wire', 'anchor'):
            assert exported['witness'][key] == streamed['witness'][key]
        witness = exported['witness']
        x = witness['input']
        y = x if exported['obligation'] == 'outputs' else witness['anchor']
        assert x in xs and y in xs
        assert images[x, y] != {(ideal(spec, x), ideal(spec, y)): Fraction(1)}
    # Both kinds of positive occur: some rest on LRAT proofs, some on the rebuilt graph alone.
    assert positives >= 20 and proved_queries > 0 and 0 < structural_only < positives
    forbid_solvers(monkeypatch)
    for src, spec, exported in bundles:
        checked = consume(src, spec, exported['bundle'], exported)
        assert checked['status'] == 'proved' and checked['independent_unsat_checked'], checked
        assert checked['proved_queries'] == exported['proved_queries']
        assert checked['semantic_kernel_formally_verified'] is False


@pytest.mark.sat
@pytest.mark.parametrize('mutant', [False, True])
def test_dense_case_32_both_directions(mutant, monkeypatch):
    src, spec = dense_case(32, mutant)
    streamed = verify_stream(src, spec, backend='sat')
    exported = export_stream_proof(src, spec)
    if mutant:
        assert streamed['status'] == exported['status'] == 'not_proved'
        assert exported['obligation'] == streamed['obligation'] == 'outputs'
        assert exported['witness']['wire'] == streamed['witness']['wire']
        assert exported['bundle'] is None and not exported['independent_unsat_checked']
        return
    assert streamed['status'] == 'equivalent'
    assert exported['status'] == 'proved' and exported['proved_queries'] == 1
    assert exported['graph_nodes'] == streamed['graph_nodes']
    entry, = exported['bundle']['proofs']
    assert entry['obligation'] == 'outputs' and entry['wire'] == 2 * 32 + 1
    forbid_solvers(monkeypatch)
    checked = consume(src, spec, exported['bundle'], exported)
    assert checked['status'] == 'proved' and checked['checked_steps'] >= 1


@pytest.mark.sat
def test_every_obligation_kind_is_proved_and_refuted_like_verify_stream(mixed):
    src, spec, exported = mixed
    proofs = exported['bundle']['proofs']
    labels = [(p['obligation'], p['operation_index'], p['wire']) for p in proofs]
    assert labels == [('irreversible_record', 6, 9), ('outputs', None, 10),
                      ('branch_phase', None, None)]
    assert exported['queries'] == 1 + spec['width'] + 1  # one event, every output, the phase
    for drop, obligation in (('record', 'irreversible_record'), ('phase', 'branch_phase'),
                             ('output', 'outputs')):
        bad_src, bad_spec = mixed_case(drop=drop)
        streamed = verify_stream(bad_src, bad_spec, backend='sat')
        refuted = export_stream_proof(bad_src, bad_spec)
        assert streamed['status'] == refuted['status'] == 'not_proved'
        assert streamed['obligation'] == refuted['obligation'] == obligation
        assert refuted['witness']['operation_index'] == streamed['witness']['operation_index']
        # A bundle of the correct source is no proof of the mutant, even relabelled with its pins.
        bad_pins = pins_of(bad_src, bad_spec)
        relabelled = {**exported['bundle'], 'source_sha256': bad_pins['source_sha256'],
                      'contract_sha256': bad_pins['contract_sha256']}
        for candidate in (exported['bundle'], relabelled):
            assert consume(bad_src, bad_spec, candidate, bad_pins)['status'] == 'invalid'
    again = export_stream_proof(src, spec)
    assert [p['cnf'] for p in again['bundle']['proofs']] == [p['cnf'] for p in proofs]


@pytest.mark.sat
def test_consumer_imports_no_solver_and_no_producer(mixed, tmp_path):
    import symq

    src, spec, exported = mixed
    data = tmp_path / 'case.json'
    data.write_text(json.dumps({'source': src, 'contract': spec, 'bundle': exported['bundle'],
                                'pins': [exported['source_sha256'], exported['contract_sha256']]}))
    script = (
        "import json, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "class Block:\n"
        "    def find_spec(self, name, *args):\n"
        "        if name.split('.')[0] == 'pysat' or name == 'symq.labs.lrat_export':\n"
        "            raise ImportError(name)\n"
        "sys.meta_path.insert(0, Block())\n"
        "from symq.labs.stream_proof_bundle import check_stream_proof\n"
        "case = json.load(open(sys.argv[2]))\n"
        "result = check_stream_proof(case['source'], case['contract'], case['bundle'],\n"
        "    expected_source_sha256=case['pins'][0], expected_contract_sha256=case['pins'][1])\n"
        "assert 'pysat' not in sys.modules and 'symq.labs.lrat_export' not in sys.modules\n"
        "print(json.dumps(result))\n"
    )
    package_root = str(Path(symq.__file__).resolve().parents[1])
    done = subprocess.run([sys.executable, '-I', '-c', script, package_root, str(data)],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)
    assert result['status'] == 'proved' and result['proved_queries'] == 3


@pytest.mark.sat
def test_any_changed_byte_field_or_query_list_is_refused(mixed):
    src, spec, exported = mixed
    bundle, pins = exported['bundle'], exported
    assert consume(src, spec, bundle, pins)['status'] == 'proved'

    def refused(candidate):
        result = consume(src, spec, candidate, pins)
        assert result['status'] == 'invalid' and not result['independent_unsat_checked'], result
        assert 'proved_queries' not in result and 'checked_steps' not in result

    for key, value in {'kind': 'other', 'theorem': 'channel_equality', 'encoder': 'other',
                       'schema_version': True, 'source_sha256': '0' * 64,
                       'contract_sha256': '0' * 64, 'proofs': {}}.items():
        refused({**bundle, key: value})
    refused({key: value for key, value in bundle.items() if key != 'proofs'})
    refused({**bundle, 'extra': None})

    class Key(str):
        pass

    refused({Key(key): value for key, value in bundle.items()})
    entries = bundle['proofs']
    for position in range(len(entries)):
        for key, value in (('query', entries[position]['query'] + 1), ('query', True),
                           ('obligation', 'outputs' if position != 1 else 'branch_phase'),
                           ('operation_index', 7), ('wire', 0), ('cnf_sha256', '0' * 64),
                           ('lrat_sha256', '0' * 64), ('lrat', ''), ('cnf', '')):
            changed = copy.deepcopy(bundle)
            changed['proofs'][position][key] = value
            refused(changed)
        changed = copy.deepcopy(bundle)
        changed['proofs'][position]['extra'] = 0
        refused(changed)
        dropped = copy.deepcopy(bundle)
        del dropped['proofs'][position]
        refused(dropped)
        duplicated = copy.deepcopy(bundle)
        duplicated['proofs'].insert(position, copy.deepcopy(entries[position]))
        refused(duplicated)
    for order in ([1, 0, 2], [0, 2, 1], [2, 1, 0]):
        refused({**bundle, 'proofs': [copy.deepcopy(entries[i]) for i in order]})
    refused({**bundle, 'proofs': []})
    refused({**bundle, 'proofs': [*copy.deepcopy(entries), copy.deepcopy(entries[-1])]})
    rng = random.Random(167)
    for position, entry in enumerate(entries):
        for key in ('cnf', 'lrat'):
            text = entry[key]
            for index in {0, len(text) - 2, *rng.sample(range(len(text)), 12)}:
                replacement = 'x' if text[index] != 'x' else 'y'
                mutated = text[:index] + replacement + text[index + 1:]
                stale = copy.deepcopy(bundle)
                stale['proofs'][position][key] = mutated
                refused(stale)  # the claimed digest no longer matches
                rehashed = copy.deepcopy(stale)
                rehashed['proofs'][position][f'{key}_sha256'] = hashlib.sha256(
                    mutated.encode()).hexdigest()
                refused(rehashed)  # the formula is not the rebuilt one, or the trace is invalid
        # A well-formed trace whose inference is wrong: drop the conflicting hint of one step.
        lines = entry['lrat'].splitlines(keepends=True)
        for step, line in enumerate(lines):
            words = line.split()
            weakened = ' '.join(words[:-2] + words[-1:]) + '\n'
            trace = ''.join(lines[:step] + [weakened] + lines[step + 1:])
            changed = copy.deepcopy(bundle)
            changed['proofs'][position].update(
                lrat=trace, lrat_sha256=hashlib.sha256(trace.encode()).hexdigest())
            refused(changed)


@pytest.mark.sat
def test_wrong_pins_sources_and_a_trivial_contradiction_are_refused(mixed):
    src, spec, exported = mixed
    bundle = exported['bundle']
    for pins in ({**exported, 'source_sha256': '0' * 64},
                 {**exported, 'contract_sha256': '0' * 64}):
        assert consume(src, spec, bundle, pins)['status'] == 'invalid'
    other_src, other_spec = dense_case(4)
    other = export_stream_proof(other_src, other_spec)
    assert other['status'] == 'proved'
    # A genuine bundle of another source, and this bundle with the other source's own pins.
    assert consume(src, spec, other['bundle'], exported)['status'] == 'invalid'
    assert consume(other_src, other_spec, bundle, other)['status'] == 'invalid'
    moved = copy.deepcopy(spec)
    moved['legal_addresses'] = [0]
    assert consume(src, moved, bundle, exported)['status'] == 'invalid'
    moved_pins = pins_of(src, moved)
    assert consume(src, moved, bundle, moved_pins)['status'] == 'invalid'
    relabelled = {**bundle, 'contract_sha256': moved_pins['contract_sha256']}
    assert consume(src, moved, relabelled, moved_pins)['status'] == 'invalid'
    longer = copy.deepcopy(src)
    longer['ops'].append(operation('neg'))
    assert consume(longer, spec, bundle, exported)['status'] == 'invalid'
    fake = copy.deepcopy(bundle)
    fake['proofs'][0].update(cnf='p cnf 1 2\n1 0\n-1 0\n', lrat='3 0 1 2 0\n')
    for key in ('cnf', 'lrat'):
        text = fake['proofs'][0][key]
        fake['proofs'][0][f'{key}_sha256'] = hashlib.sha256(text.encode()).hexdigest()
    entry = fake['proofs'][0]
    assert lrat_rup.check_lrat(entry['cnf'], entry['lrat'],
                               expected_cnf_sha256=entry['cnf_sha256'])['verified_unsat']
    assert consume(src, spec, fake, exported)['status'] == 'invalid'
    with pytest.raises(ValueError):
        consume(src, spec, bundle, {**exported, 'source_sha256': 'ABC'})


@pytest.mark.sat
def test_fake_or_failing_producers_never_create_a_bundle(monkeypatch):
    src, spec = mixed_case()
    real = lrat_export.prove_cnf
    fakes = [
        lambda cnf, **kwargs: {'status': 'proof_checked', 'lrat': ''},
        lambda cnf, **kwargs: {'status': 'proof_checked', 'lrat': '3 0 1 2 0\n'},
        lambda cnf, **kwargs: {'status': 'proof_checked', 'lrat': None},
        lambda cnf, **kwargs: {**real(cnf, **kwargs),
                               'lrat': real('p cnf 1 2\n1 0\n-1 0\n')['lrat']},
    ]
    for fake in fakes:
        monkeypatch.setattr(lrat_export, 'prove_cnf', fake)
        result = export_stream_proof(src, spec)
        assert result['status'] == 'invalid' and result['bundle'] is None, result
        assert not result['independent_unsat_checked']
    for status in ('proof_rejected', 'inconclusive'):
        monkeypatch.setattr(lrat_export, 'prove_cnf',
                            lambda cnf, status=status, **kwargs: {'status': status,
                                                                  'reason': 'injected'})
        result = export_stream_proof(src, spec)
        assert result['status'] == 'inconclusive' and result['bundle'] is None
        assert result['prover_status'] == status and result['query'] == 0
        assert result['query_obligation'] == ['irreversible_record', 6, 9]
    monkeypatch.setattr(lrat_export, 'prove_cnf',
                        lambda cnf, **kwargs: {'status': 'satisfiable', 'model': []})
    with pytest.raises(InternalInconsistency):
        export_stream_proof(src, spec)  # a model the graph refutes is a bug, never a verdict
    monkeypatch.setattr(lrat_export, 'prove_cnf', real)

    def unavailable():
        raise SatUnavailable('injected absence of python-sat')

    monkeypatch.setattr(lrat_export, '_new_solver', unavailable)
    assert export_stream_proof(src, spec)['status'] == 'unsupported'
    # Structural queries need no producer: chain(16) reduces every query to the zero edge.
    structural = export_stream_proof(*chain(16))
    assert structural['status'] == 'proved' and structural['bundle']['proofs'] == []
    assert structural['structural_queries'] == structural['queries'] == 6


@pytest.mark.sat
def test_a_drifting_obligation_schedule_is_an_internal_error(monkeypatch):
    src, spec = mixed_case()
    schedule = stream_proof_bundle._schedule
    monkeypatch.setattr(stream_proof_bundle, '_schedule', lambda s, c: schedule(s, c)[1:])
    with pytest.raises(InternalInconsistency):
        export_stream_proof(src, spec)
    monkeypatch.setattr(stream_proof_bundle, '_schedule',
                        lambda s, c: [*schedule(s, c), schedule(s, c)[-1]])
    with pytest.raises(InternalInconsistency):
        export_stream_proof(src, spec)


@pytest.mark.sat
@pytest.mark.parametrize('limits', [
    lrat_rup.Limits(max_bytes=64), lrat_rup.Limits(max_steps=1), lrat_rup.Limits(max_visits=10),
    lrat_rup.Limits(max_variables=10), lrat_rup.Limits(max_clauses=10),
    lrat_rup.Limits(max_seconds=1e-9),
])
def test_tiny_proof_limits_are_inconclusive_never_positive(mixed, limits):
    src, spec, exported = mixed
    produced = export_stream_proof(src, spec, limits=limits)
    assert produced['status'] == 'inconclusive' and produced['bundle'] is None, produced
    assert not produced['independent_unsat_checked']
    checked = consume(src, spec, exported['bundle'], exported, limits=limits)
    assert checked['status'] == 'inconclusive' and not checked['independent_unsat_checked']


@pytest.mark.sat
def test_call_caps_and_sessions_are_inconclusive_or_refused(mixed):
    src, spec, exported = mixed
    for caps in ({'max_terms': 10}, {'max_graph_nodes': 2}, {'max_seconds': 1e-9},
                 {'max_json_items': 10}, {'budget': Budget(max_seconds=1e-9)}):
        assert export_stream_proof(src, spec, **caps)['status'] == 'inconclusive', caps
        assert consume(src, spec, exported['bundle'], exported, **caps)['status'] == 'inconclusive'
    with VerificationSession(Budget(max_terms=10)):
        assert export_stream_proof(src, spec)['status'] == 'inconclusive'
        assert consume(src, spec, exported['bundle'], exported)['status'] == 'inconclusive'
    for cap in ({'max_nodes': 1}, {'max_bytes': 1}):
        with VerificationSession(Budget(**cap)), pytest.raises(ValueError):
            export_stream_proof(src, spec)
    with pytest.raises(TypeError):
        export_stream_proof(src, spec, limits={'max_bytes': 1})
    with pytest.raises(ValueError):
        export_stream_proof(src, spec, max_terms=0)
    with pytest.raises(ValueError):
        export_stream_proof({'kind': 'hybrid'}, spec)


@pytest.mark.sat
@pytest.mark.parametrize('side', ['consumer', 'producer'])
@pytest.mark.parametrize('when', ['first', 'last'])
def test_deadline_after_kernel_success_is_not_positive(mixed, monkeypatch, side, when):
    src, spec, exported = mixed
    original, clock = lrat_rup.check_lrat, Guard.check_time
    # The producer's kernel runs inside prove_cnf, then again in its own consumer call.
    calls = len(exported['bundle']['proofs']) * (1 if side == 'consumer' else 2)
    expire_after = 1 if when == 'first' else calls
    expired, seen = [False], [0]

    def late(self):
        if expired[0]:
            raise ResourceLimitExceeded('after independent check', 1, 2)
        return clock(self)

    def check_then_expire(*args, **kwargs):
        result = original(*args, **kwargs)
        assert result['status'] == 'verified_unsat'
        seen[0] += 1
        expired[0] = seen[0] >= expire_after
        return result

    monkeypatch.setattr(Guard, 'check_time', late)
    monkeypatch.setattr(lrat_rup, 'check_lrat', check_then_expire)
    if side == 'consumer':
        result = consume(src, spec, exported['bundle'], exported)
        assert 'checked_steps' not in result and 'proved_queries' not in result
    else:
        result = export_stream_proof(src, spec)
        assert result['bundle'] is None
    assert seen[0] == expire_after
    assert result['status'] == 'inconclusive' and not result['independent_unsat_checked']


def test_describe_matches_verify_stream_pins_without_a_solver(monkeypatch):
    forbid_solvers(monkeypatch)
    src, spec = mixed_case()
    pins = pins_of(src, spec)
    streamed = verify_stream(src, spec)  # the ANF route: no solver either
    assert pins['source_sha256'] == streamed['source_sha256']
    assert pins['contract_sha256'] == streamed['contract_sha256']
    assert describe_stream_obligation(src, spec, max_json_items=10)['status'] == 'inconclusive'
    wide = contract(14, address=tuple(range(13)), target=(13,), clean=(), borrowed=(),
                    table=[0] * (1 << 13), legal=(0,))
    assert describe_stream_obligation(program(14), wide)['status'] == 'unsupported'


@pytest.mark.sat
def test_benchmark_harness_smoke_reports_agreement_and_overhead():
    from benchmarks import stream_proofs

    record = stream_proofs.run(repetitions=1, cohort=2, sizes=(4,))
    assert record['disagreements'] == [] and record['unsupported'] == []
    assert {t['method'] for t in record['trials']} == {'verify', 'export', 'check'}
    assert [row['case'] for row in record['summary']] == ['cohort-00', 'cohort-01', 'dense-4',
                                                           'dense-4-mutant']
    text = stream_proofs.report(json.loads(json.dumps(record)))
    assert '| `dense-4-mutant` | not_proved | not_proved |' in text
    assert 'no stop rule' in text and 'disagreement' in text


def test_the_evidence_page_is_regenerated_from_its_checksummed_record():
    from benchmarks import stream_proofs

    evidence = Path(__file__).resolve().parents[1] / "docs" / "evidence"
    record_path = evidence / "data" / "2026-11-30-stream-proofs" / "stream-proofs.json"
    sums = dict(reversed(line.split()) for line in
                (record_path.parent / "SHA256SUMS").read_text("utf-8").splitlines() if line)
    assert hashlib.sha256(record_path.read_bytes()).hexdigest() == sums[record_path.name]
    text = record_path.read_text("utf-8")
    assert "/home/" not in text and "/tmp/" not in text and "/root" not in text
    record = json.loads(text)
    assert record["software"]["git_dirty"] is False
    assert (record["repetitions"], record["cohort"], record["sizes"]) == (15, 40, [8, 16, 32])
    assert [case["id"] for case in record["cases"]] == [
        case["id"] for case in stream_proofs.cases(40, (8, 16, 32))]
    assert record["disagreements"] == [] and record["unsupported"] == []
    page = (evidence / "2026-11-30-stream-proofs.md").read_text("utf-8")
    start, end = "<!-- stream-proofs:report -->\n", "<!-- /stream-proofs:report -->"
    block = page.split(start, 1)[1].split(end, 1)[0].strip()
    assert block == stream_proofs.report(record).strip()
