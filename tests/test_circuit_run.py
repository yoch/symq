"""``Circuit.run`` against the former loop, on every input of random circuits.

The loop no longer unpacks ``*controls, target`` nor calls ``all``; the reference below is the
former body, kept literally. Gates of one to seven qubits, repeated controls on other gates and
the ``check`` path are all covered; with ``check`` the callback must run once per gate during
validation and once per gate during the run.
"""
from __future__ import annotations

import random

import pytest

from symq import Circuit
from symq.generators import random_circuit


def reference(circuit: Circuit, value: int) -> int:
    for gate in circuit.gates:
        *controls, target = gate.qubits
        if all(value & (1 << c) for c in controls):
            value ^= 1 << target
    return value


@pytest.mark.parametrize("seed", range(30))
def test_run_matches_the_former_loop_on_every_input(seed):
    rng = random.Random(seed)
    width = rng.randrange(1, 9)
    circuit = random_circuit(width, rng.randrange(0, 40), rng, max_controls=min(6, width - 1))
    calls = []
    for value in range(1 << width):
        expected = reference(circuit, value)
        assert circuit.run(value) == expected
        calls.clear()
        assert circuit.run(value, check=lambda: calls.append(None)) == expected
        assert len(calls) == 2 * len(circuit.gates), "once per gate in validate, once in the run"


def test_every_arity_fires_only_when_all_controls_are_one():
    for arity in range(1, 8):
        circuit = Circuit(arity).mcx(*range(arity - 1), arity - 1) if arity > 1 else Circuit(1).x(0)
        for value in range(1 << arity):
            controls_set = all(value >> c & 1 for c in range(arity - 1))
            flipped = value ^ (1 << (arity - 1)) if controls_set else value
            assert circuit.run(value) == flipped == reference(circuit, value)
