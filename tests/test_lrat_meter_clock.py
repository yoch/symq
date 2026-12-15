"""A deadline that passes while a proof is processed must never let a positive result out.

``Meter.tick`` reads the clock on its first call and then once every 256 visits, so a tick is no
longer a clock read. Every producer therefore reads the clock with ``check_time`` once its result
is built. The clock here advances by one unit per visit, so for every deadline strictly before
the end of the work the deadline passes *between* two clock reads; only a final read can see it.
Expiring the clock at the k-th read (``tests/test_lrat_rup.py``) cannot detect a missing final
read, since a read that does not happen has no index.
"""
from __future__ import annotations

import hashlib

import pytest

from symq.labs import lrat_export as producer
from symq.labs import lrat_lean
from symq.labs import lrat_rup as kernel

CNF = 'p cnf 2 4\n1 2 0\n-1 2 0\n1 -2 0\n-1 -2 0\n'
DRUP = ['d 1 2 0', '2 0', '0']
PIN = hashlib.sha256(CNF.encode('ascii')).hexdigest()
PROOF = producer.elaborate_drup(CNF, list(DRUP))  # under the real clock


@pytest.fixture
def visit_clock(monkeypatch):
    """Make ``time.perf_counter`` return the visits of the meter created last."""
    meters = []
    original = kernel.Meter.__init__

    def register(self, *args, **kwargs):
        meters.append(self)
        original(self, *args, **kwargs)

    monkeypatch.setattr(kernel.Meter, '__init__', register)
    monkeypatch.setattr(kernel.time, 'perf_counter',
                        lambda: float(getattr(meters[-1], 'visits', 0)) if meters else 0.0)
    return meters


def _visits_and_result(meters, run, max_seconds):
    meters.clear()
    result = run(kernel.Limits(max_seconds=max_seconds))
    return meters[-1].visits, result


def _check(limits):
    result = kernel.check_lrat(CNF, PROOF, expected_cnf_sha256=PIN, limits=limits)
    return result['verified_unsat']


def _emit(limits):
    result = lrat_lean.emit_lean(CNF, PROOF, expected_cnf_sha256=PIN, limits=limits)
    return result['status'] == 'emitted'


def _elaborate(limits):
    try:
        producer.elaborate_drup(CNF, list(DRUP), limits=limits)
    except kernel.ProofLimit:
        return False
    return True


def _elaborate_scan(limits):
    try:
        producer.elaborate_drup(CNF, list(DRUP), limits=limits, method='scan')
    except kernel.ProofLimit:
        return False
    return True


def _elaborate_report(limits):
    try:
        producer.elaborate_drup_report(CNF, list(DRUP), limits=limits, trim=False)
    except kernel.ProofLimit:
        return False
    return True


@pytest.mark.parametrize('run', [_check, _emit, _elaborate, _elaborate_scan, _elaborate_report],
                         ids=['check_lrat', 'emit_lean', 'elaborate_drup', 'elaborate_drup[scan]',
                              'elaborate_drup_report[untrimmed]'])
def test_a_deadline_passing_during_the_work_is_always_seen(visit_clock, run):
    total, positive = _visits_and_result(visit_clock, run, 10.0 ** 9)
    assert positive and total > 3
    for deadline in range(1, total):
        _visits, positive = _visits_and_result(visit_clock, run, deadline - 0.5)
        assert not positive, f'positive result although the deadline passed at visit {deadline}'


def test_the_tick_reads_the_clock_on_its_first_visit_and_then_every_256(monkeypatch):
    reads = []
    monkeypatch.setattr(kernel.time, 'perf_counter', lambda: reads.append(None) or 0.0)
    meter = kernel.Meter(kernel.Limits())
    construction = len(reads)
    meter.tick()
    assert len(reads) - construction == 1
    for _ in range(255):
        meter.tick()
    assert len(reads) - construction == 1, 'visits 2-256 do not read the clock'
    meter.tick()
    assert len(reads) - construction == 2, 'visit 257 does'
    meter.tick(1000)
    assert len(reads) - construction == 3, 'one large count is one read'
