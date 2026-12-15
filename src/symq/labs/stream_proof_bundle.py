"""Portable LRAT proofs for the SAT route of ``anchored_stream.verify_stream`` (research).

``verify_stream(backend="sat")`` answers every violation query with one incremental Glucose
instance and records UNSAT nowhere. This module runs the SAME execution
(``anchored_stream._execute`` on the same frozen documents, with ``verify_stream``'s defaults)
through a Boolean graph whose queries are answered differently, by :func:`_derive`, the one
enumeration both sides share:

- the untrusted producer encodes each query that reaches a solver as a fresh CLOSED CNF (the
  graph prefix ending at the query root, the unit of the true constant and the unit of the
  root), asks ``lrat_export.prove_cnf`` for a kernel-checked LRAT refutation, and turns a model
  into the same graph-evaluated, scalar-replayed refutation ``verify_stream`` reports;
- the consumer imports no SAT solver: it rebuilds the graph and every query in the same order,
  regenerates each CNF byte for byte, compares pins and hashes, and runs
  ``lrat_rup.check_lrat`` on every proof.

Queries the graph reduces to the zero edge are re-derived, never proved: hash-consing,
constant folding and XOR cancellation stay in the trusted base, as in ``phase_proof_bundle``.
``verify_stream`` itself, its defaults and its ``portable_certificate: False`` are unchanged.
"""
from __future__ import annotations

import hashlib
import math
import time
from types import SimpleNamespace

from symq.errors import InternalInconsistency, ResourceLimitExceeded, SatUnavailable
from symq.labs import anchored_kraus as reference
from symq.labs import anchored_stream as stream
from symq.labs import lrat_rup as kernel
from symq.labs.kraus_graph import Graph
from symq.labs.phase_proof_bundle import _encode_graph
from symq.resources import Budget, Guard, intersect_budgets

_KIND = 'symq_stream_kraus_lrat_rup'
_THEOREM = 'anchored_stream_table_isometry_v1'
_ENCODER = 'stream-dag-prefix-cnf-v1'
_KEYS = frozenset({'kind', 'schema_version', 'theorem', 'encoder', 'source_sha256',
                   'contract_sha256', 'proofs'})
_ENTRY_KEYS = frozenset({'query', 'obligation', 'operation_index', 'wire', 'cnf_sha256',
                         'lrat_sha256', 'cnf', 'lrat'})
_OBLIGATIONS = ('irreversible_record', 'outputs', 'branch_phase')
_MAX_WIDTH = 256
"""The widest source ``anchored_kraus._freeze`` accepts: it bounds the number of queries."""


class _Unproved(Exception):
    """A solver query that is not refuted by a checked proof: no conclusion."""

    def __init__(self, query, label, status, reason):
        super().__init__(reason)
        self.query, self.label, self.status = query, label, status


def _digest(text):
    return hashlib.sha256(text.encode('ascii')).hexdigest()


def _bounds(limits):
    bounds = kernel.Limits() if limits is None else limits
    if type(bounds) is not kernel.Limits:
        raise TypeError('exact proof Limits required')
    bounds.validate()
    return bounds


def _pin(value):
    if type(value) is not str or kernel._PIN.fullmatch(value) is None:
        raise ValueError('independently pinned lowercase SHA-256 required')


def _guard(budget, max_terms, max_seconds, *caps):
    """The whole call's guard, built as ``verify_stream`` builds its own."""
    for cap in (max_terms, *caps):
        reference._integer(cap, 1)
    if type(max_seconds) not in (int, float) or not math.isfinite(max_seconds) or max_seconds <= 0:
        raise ValueError('finite positive seconds required')
    if budget is not None and type(budget) is not Budget:
        raise TypeError('Budget or None required')
    guard = Guard(intersect_budgets(Budget(max_terms=max_terms, max_seconds=max_seconds),
                                    budget or Budget()))
    if guard.budget.max_nodes is not None or guard.budget.max_bytes is not None:
        raise ValueError('max_nodes/max_bytes are not supported by this research engine')
    return guard


def _documents(source, contract, guard, max_operations, max_json_items):
    """Detached snapshots, the frozen pair and its pins, exactly as ``verify_stream`` makes them."""
    source = stream._snapshot(source, guard, max_json_items, [0])
    contract = stream._snapshot(contract, guard, max_json_items, [0])
    frozen, spec = reference._freeze(source, contract, max_operations)
    pins = {'source_sha256': reference._hash(frozen), 'contract_sha256': reference._hash(spec)}
    guard.check_time()
    return source, contract, frozen, spec, pins


def _schedule(source, spec):
    """Labels ``(obligation, operation index, wire)`` of the queries ``_execute`` poses, in order.

    Descriptive only: what is proved is fixed by the rebuilt CNF. ``_QueryGraph`` checks each
    label against the operation being executed, and :func:`_derive` checks the count.
    """
    labels = [('irreversible_record', i, op['wires'][0]) for i, op in enumerate(source['ops'])
              if op['kind'] in ('measure_z', 'reset')]
    labels += [('outputs', None, q) for q in range(spec['width'])]
    labels.append(('branch_phase', None, None))
    return labels


class _QueryGraph(Graph):
    """``verify_stream``'s graph with its solver call replaced by ``answer``.

    Node construction, simplification, anchoring and evaluation are inherited unchanged; only
    ``witness`` differs, and it never creates a solver. A query reduced to the zero edge is
    counted as structural; one reduced to the one edge refutes as ``Graph.witness`` does.
    """

    def __init__(self, guard, max_nodes, labels, operations, answer):
        super().__init__(guard, max_nodes)
        self.labels, self.operations, self.answer = labels, operations, answer
        self.steps = self.structural = self.solver_queries = 0

    def retained(self, values):
        self.steps += 1  # _execute calls this once at the start of every operation
        super().retained(values)

    def witness(self, expression):
        self.check()
        index = self.queries
        self.queries += 1
        if index >= len(self.labels):
            raise InternalInconsistency('more queries than the obligation schedule')
        label = self.labels[index]
        if self.steps != (self.operations if label[1] is None else label[1] + 1):
            raise InternalInconsistency('query posed outside its scheduled operation')
        if expression == self.zero:
            self.structural += 1
            return None
        if expression == self.one:
            return 0
        self.solver_queries += 1
        return self.answer(self, index, label, expression)


def _query_graph(frozen, spec, guard, max_graph_nodes, answer):
    return _QueryGraph(guard, max_graph_nodes, _schedule(frozen, spec), len(frozen['ops']), answer)


def _derive(frozen, spec, graph, guard):
    """Run ``verify_stream``'s SAT-route execution; ``graph.answer`` gets every solver query.

    The call is ``verify_stream``'s own (``collect_slots=True``, the minterm table and the
    Shannon domain). ``answer(graph, index, label, root)`` returns ``None`` for a refuted
    (UNSAT) query, or a satisfying assignment that ``_execute`` replays on the scalar source.
    """
    try:
        outcome = stream._execute(frozen, spec, graph, guard, True)
    finally:
        graph.close()
    if outcome['status'] == 'equivalent' and graph.queries != len(graph.labels):
        raise InternalInconsistency('obligation schedule and execution disagree')
    guard.check_time()
    return outcome


def _encode(graph, root, guard, bounds):
    """The closed CNF of one query: nodes ``1..|root|``, unit true, unit root.

    The prefix ends at the root, which every node of its cone precedes. The Tseitin templates
    are ``phase_proof_bundle._encode_graph``'s, so the two bundles share one encoder.
    """
    return _encode_graph(SimpleNamespace(nodes=graph.nodes[:abs(root) + 1]), root, guard, bounds)


def _metrics(graph):
    if graph is None:
        return {}
    return {'queries': graph.queries, 'structural_queries': graph.structural,
            'solver_queries': graph.solver_queries, 'graph_nodes': len(graph.nodes) - 1}


def _entries(bundle, guard, bounds, max_operations):
    """Validate the closed bundle schema; return its two claimed pins and detached entries."""
    if (type(bundle) is not dict or any(type(key) is not str for key in bundle)
            or set(bundle) != _KEYS):
        raise kernel.InvalidProof('closed stream proof bundle fields required')
    if type(bundle['schema_version']) is not int or bundle['schema_version'] != 1:
        raise kernel.InvalidProof('unsupported bundle schema')
    for key in ('kind', 'theorem', 'encoder', 'source_sha256', 'contract_sha256'):
        if type(bundle[key]) is not str:
            raise kernel.InvalidProof('bundle identity fields must be exact strings')
    if bundle['kind'] != _KIND or bundle['theorem'] != _THEOREM or bundle['encoder'] != _ENCODER:
        raise kernel.InvalidProof('bundle kind, theorem or encoder mismatch')
    proofs = bundle['proofs']
    if type(proofs) is not list:
        raise kernel.InvalidProof('proof list required')
    if len(proofs) > max_operations + _MAX_WIDTH + 1:
        raise kernel.InvalidProof('more proofs than any source has queries')
    entries, size = [], 0
    for entry in proofs:
        guard.check_time()
        if (type(entry) is not dict or any(type(key) is not str for key in entry)
                or set(entry) != _ENTRY_KEYS):
            raise kernel.InvalidProof('closed proof entry fields required')
        if type(entry['query']) is not int or entry['query'] < 0:
            raise kernel.InvalidProof('query index must be an exact natural number')
        if type(entry['obligation']) is not str or entry['obligation'] not in _OBLIGATIONS:
            raise kernel.InvalidProof('unknown obligation')
        for key in ('operation_index', 'wire'):
            if entry[key] is not None and (type(entry[key]) is not int or entry[key] < 0):
                raise kernel.InvalidProof(f'{key} must be null or an exact natural number')
        for key in ('cnf_sha256', 'lrat_sha256', 'cnf', 'lrat'):
            if type(entry[key]) is not str or not entry[key].isascii():
                raise kernel.InvalidProof(f'{key} must be an exact ASCII string')
        size += len(entry['cnf']) + len(entry['lrat'])
        if size > bounds.max_bytes:
            raise kernel.ProofLimit('bundle byte limit')
        entries.append(dict(entry))  # strings and ints only: a shallow copy detaches it
    return (bundle['source_sha256'], bundle['contract_sha256']), entries


def describe_stream_obligation(source, contract, *, budget=None, max_seconds=10.0,
                               max_operations=100000, max_json_items=1000000):
    """Source and contract pins, computed as ``verify_stream`` computes them, with no solver.

    ``ready`` means only that both documents are well formed; nothing is proved. Trust these
    pins only as far as the documents they were computed from are trusted.
    """
    guard = _guard(budget, 100000, max_seconds, max_operations, max_json_items)
    try:
        _s, _c, _f, _spec, pins = _documents(source, contract, guard, max_operations,
                                             max_json_items)
        guard.check_time()
        return {'status': 'ready', 'proved': False, **pins}
    except (reference.Limit, ResourceLimitExceeded) as error:
        return {'status': 'inconclusive', 'proved': False, 'reason': str(error)}
    except reference.Capacity as error:
        return {'status': 'unsupported', 'proved': False, 'reason': str(error)}


def check_stream_proof(source, contract, bundle, *, expected_source_sha256,
                       expected_contract_sha256, budget=None, limits=None, max_terms=100000,
                       max_seconds=10.0, max_operations=100000, max_json_items=1000000,
                       max_graph_nodes=100000):
    """Rebuild every query of the trusted documents and check the bundle, with NO SAT call.

    The two pins come from the consumer, not from the bundle. Each proof must belong to the
    rebuilt query at the same position, on byte-identical CNF, and pass ``lrat_rup``; every
    other query must reduce to the zero edge in the rebuilt graph, and the rebuilt execution
    must reach ``equivalent``. ``max_terms`` caps the literal tokens of each rebuilt CNF;
    ``limits`` bounds each proof check and the bundle's total text. The streaming reduction,
    the graph simplifications, the CNF encoder and Python stay in the trusted base.
    """
    guard = _guard(budget, max_terms, max_seconds, max_operations, max_json_items,
                   max_graph_nodes)
    bounds = _bounds(limits)
    _pin(expected_source_sha256)
    _pin(expected_contract_sha256)
    started = time.perf_counter()
    result = {'status': 'invalid', 'independent_unsat_checked': False,
              'semantic_kernel_formally_verified': False, 'controlled_use_authorized': False,
              'theorem': _THEOREM}
    try:
        guard.check_time()
        claimed, entries = _entries(bundle, guard, bounds, max_operations)
        _s, _c, frozen, spec, pins = _documents(source, contract, guard, max_operations,
                                                max_json_items)
        expected = (expected_source_sha256, expected_contract_sha256)
        if (pins['source_sha256'], pins['contract_sha256']) != expected or claimed != expected:
            raise kernel.InvalidProof('proof is not bound to the expected source and contract')
        used, steps = [0], [0]

        def answer(dag, index, label, root):
            if used[0] >= len(entries):
                raise kernel.InvalidProof(f'no proof for rebuilt query {index}')
            entry = entries[used[0]]
            used[0] += 1
            if (entry['query'], entry['obligation'], entry['operation_index'],
                    entry['wire']) != (index, *label):
                raise kernel.InvalidProof('proof list does not follow the rebuilt queries')
            cnf = _encode(dag, root, guard, bounds)
            digest = _digest(cnf)
            if entry['cnf'] != cnf or entry['cnf_sha256'] != digest:
                raise kernel.InvalidProof(f'CNF of query {index} differs from the rebuilt one')
            if _digest(entry['lrat']) != entry['lrat_sha256']:
                raise kernel.InvalidProof(f'LRAT digest mismatch at query {index}')
            checked = kernel.check_lrat(cnf, entry['lrat'], expected_cnf_sha256=digest,
                                        limits=bounds, absolute_deadline=guard.deadline)
            if checked['status'] == 'inconclusive':
                raise kernel.ProofLimit(checked.get('reason', 'incomplete proof check'))
            if checked['status'] != 'verified_unsat' or not checked['verified_unsat']:
                raise kernel.InvalidProof(checked.get('reason', 'invalid proof'))
            steps[0] += checked['steps']
            guard.check_time()  # returning None tells _execute that this query is refuted

        graph = _query_graph(frozen, spec, guard, max_graph_nodes, answer)
        outcome = _derive(frozen, spec, graph, guard)
        if outcome['status'] != 'equivalent':
            raise kernel.InvalidProof('the rebuilt obligation is refuted structurally')
        if used[0] != len(entries):
            raise kernel.InvalidProof('proofs left over after the last rebuilt query')
        guard.check_time()
        result.update(status='proved', independent_unsat_checked=True, **pins,
                      proved_queries=len(entries), checked_steps=steps[0], **_metrics(graph))
        guard.check_time()
    except (reference.Limit, ResourceLimitExceeded, kernel.ProofLimit) as error:
        result = {'status': 'inconclusive', 'independent_unsat_checked': False,
                  'theorem': _THEOREM, 'reason': str(error)}
    except kernel.InvalidProof as error:
        result = {'status': 'invalid', 'independent_unsat_checked': False,
                  'theorem': _THEOREM, 'reason': str(error)}
    except reference.Capacity as error:
        result = {'status': 'unsupported', 'independent_unsat_checked': False,
                  'theorem': _THEOREM, 'reason': str(error)}
    result['seconds'] = time.perf_counter() - started
    return result


def export_stream_proof(source, contract, *, budget=None, limits=None, max_terms=100000,
                        max_seconds=10.0, max_operations=100000, max_json_items=1000000,
                        max_graph_nodes=100000):
    """Untrusted producer: ``verify_stream(backend="sat")`` with every UNSAT answer proved.

    Each query that reaches a solver is a fresh closed CNF given to ``prove_cnf``. A model
    refutes the obligation: ``not_proved`` carries the witness, replayed on the scalar source
    as ``verify_stream`` replays it. Every UNSAT must reach ``proof_checked``; otherwise the
    export is ``inconclusive`` and names the query (``prover_status`` ``proof_rejected``: the
    trace is outside the supported RUP subset). A bundle is returned only after
    :func:`check_stream_proof` accepted it on the detached documents and the final clock
    check passed. ``max_seconds`` bounds the whole call, ``limits.max_seconds`` each proof;
    ``max_terms`` caps the literal tokens of each query's CNF (in ``verify_stream`` it caps the
    clauses of its one incremental solver), and ``limits`` each proof and the bundle's text.
    """
    from symq.labs import lrat_export

    guard = _guard(budget, max_terms, max_seconds, max_operations, max_json_items,
                   max_graph_nodes)
    bounds = _bounds(limits)
    started = time.perf_counter()
    result = {'status': 'inconclusive', 'obligation': None, 'witness': None, 'bundle': None,
              'independent_unsat_checked': False, 'theorem': _THEOREM}
    proofs, totals = [], {'cnf_bytes': 0, 'lrat_bytes': 0, 'lrat_steps': 0,
                          'prover_seconds': 0.0}
    graph = None

    def answer(dag, index, label, root):
        cnf = _encode(dag, root, guard, bounds)
        generated = lrat_export.prove_cnf(cnf, budget=Budget(absolute_deadline=guard.deadline),
                                          limits=bounds)
        totals['prover_seconds'] += generated.get('seconds', 0.0)
        status = generated.get('status')
        if status == 'satisfiable':
            model = generated.get('model')
            if type(model) is not list:
                raise InternalInconsistency('SAT answer without a model')
            positive = {literal for literal in model if type(literal) is int and literal > 0}
            assignment = sum(1 << i for i, node in dag.variables.items() if node in positive)
            if not dag.evaluate(root, assignment):
                raise InternalInconsistency('SAT assignment failed DAG replay')
            return assignment
        if status == 'proof_checked':
            proof = generated.get('lrat')
            if type(proof) is not str or not proof.isascii():
                raise kernel.InvalidProof('producer did not provide ASCII LRAT')
            totals['cnf_bytes'] += len(cnf)
            totals['lrat_bytes'] += len(proof)
            if totals['cnf_bytes'] + totals['lrat_bytes'] > bounds.max_bytes:
                raise kernel.ProofLimit('bundle byte limit')
            totals['lrat_steps'] += generated.get('proof_steps', 0)
            proofs.append({'query': index, 'obligation': label[0], 'operation_index': label[1],
                           'wire': label[2], 'cnf_sha256': _digest(cnf),
                           'lrat_sha256': _digest(proof), 'cnf': cnf, 'lrat': proof})
            return None
        if status == 'unsupported':
            raise SatUnavailable(generated.get('reason', 'proof producer unavailable'))
        raise _Unproved(index, label, status, generated.get('reason', str(status)))

    try:
        own_source, own_contract, frozen, spec, pins = _documents(
            source, contract, guard, max_operations, max_json_items)
        result.update(pins)
        graph = _query_graph(frozen, spec, guard, max_graph_nodes, answer)
        outcome = _derive(frozen, spec, graph, guard)
        result.update({key: outcome[key] for key in ('compiled_operations', 'hmr_events',
                                                     'eliminated_events')})
        if outcome['status'] != 'equivalent':
            result.update(status=outcome['status'], obligation=outcome['obligation'],
                          witness=outcome['witness'])
        else:
            bundle = {'kind': _KIND, 'schema_version': 1, 'theorem': _THEOREM,
                      'encoder': _ENCODER, **pins, 'proofs': proofs}
            fresh = check_stream_proof(
                own_source, own_contract, bundle, expected_source_sha256=pins['source_sha256'],
                expected_contract_sha256=pins['contract_sha256'],
                budget=guard.inherited_budget(), limits=bounds, max_terms=max_terms,
                max_seconds=max_seconds, max_operations=max_operations,
                max_json_items=max_json_items, max_graph_nodes=max_graph_nodes)
            if fresh['status'] != 'proved' or not fresh['independent_unsat_checked']:
                result.update(status='inconclusive' if fresh['status'] == 'inconclusive'
                              else 'invalid', reason=fresh.get('reason', 'fresh check refused'))
            else:
                result.update(status='proved', independent_unsat_checked=True, bundle=bundle,
                              semantic_kernel_formally_verified=False,
                              controlled_use_authorized=False, proved_queries=len(proofs),
                              check_seconds=fresh['seconds'], **totals)
        guard.check_time()
    except (reference.Limit, ResourceLimitExceeded, kernel.ProofLimit) as error:
        result = {'status': 'inconclusive', 'obligation': 'resources', 'reason': str(error)}
    except _Unproved as error:
        result = {'status': 'inconclusive', 'obligation': 'proof', 'reason': str(error),
                  'query': error.query, 'query_obligation': list(error.label),
                  'prover_status': error.status}
    except kernel.InvalidProof as error:
        result = {'status': 'invalid', 'obligation': 'proof', 'reason': str(error)}
    except reference.Capacity as error:
        result = {'status': 'unsupported', 'obligation': 'capacity', 'reason': str(error)}
    except SatUnavailable as error:
        result = {'status': 'unsupported', 'obligation': 'backend', 'reason': str(error)}
    if result['status'] != 'proved':
        result.update(bundle=None, independent_unsat_checked=False, theorem=_THEOREM)
        result.setdefault('witness', None)
    result.update(_metrics(graph), seconds=time.perf_counter() - started)
    return result
