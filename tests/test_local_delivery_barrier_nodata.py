"""Stdlib-only NO-DATA vs fail-closed boundary for LocalDeliveryBarrier.

Invariant locked down here: an empty synthetic queue is *no work*, not an
authority failure. ``deliver_one()`` on an empty queue must return ``False``
without consulting the authority witness, the fake sink, or the abort
callback, and without closing the barrier or mutating the revision highwater.
That is deliberately distinct from a zero/invalid authority observation,
which is fail-closed: it denies, aborts, and clears queued bytes.

Conflating the two would either revoke authority on benign idleness or treat
a genuine stale/zero observation as "nothing to do". Injected callbacks are
the only state; no database, network, provider IO, or pytest dependency.

Run with: python3 -m unittest tests/test_local_delivery_barrier_nodata.py
"""
from __future__ import annotations

import unittest

from research.fenced_authority.local_delivery_barrier import (
    LocalDeliveryBarrier,
    LocalDeliveryDenied,
    LocalSnapshot,
)


def _forbidden(*_args: object, **_kwargs: object) -> object:
    raise AssertionError("NO-DATA delivery must not touch this callback")


class NoDataVsFailClosedTest(unittest.TestCase):
    def test_empty_queue_is_nodata_not_a_revocation(self) -> None:
        gate = LocalDeliveryBarrier(
            epoch=1,
            read_current=_forbidden,       # authority must NOT be read
            fake_deliver=_forbidden,       # sink must NOT be attempted
            fake_abort=_forbidden,         # no abort on benign idleness
        )
        self.assertIs(gate.deliver_one(), False)
        evidence = gate.evidence
        self.assertEqual(evidence["queued"], 0)
        self.assertEqual(evidence["fake_deliveries"], 0)
        self.assertEqual(evidence["local_revision_highwater"], 0)
        self.assertIs(evidence["closed"], False)
        self.assertIs(evidence["synthetic_abort_called"], False)
        self.assertIs(evidence["possibly_accepted"], False)

    def test_empty_short_circuit_precedes_authority_read_after_drain(self) -> None:
        witness_calls: list[int] = []
        delivered: list[bytes] = []

        def witness() -> LocalSnapshot:
            witness_calls.append(1)
            return LocalSnapshot(1, 7, True)

        gate = LocalDeliveryBarrier(
            epoch=1,
            read_current=witness,
            fake_deliver=delivered.append,
            fake_abort=_forbidden,
        )
        # Empty queue reads no authority even before any work is staged.
        self.assertIs(gate.deliver_one(), False)
        self.assertEqual(witness_calls, [])

        gate.stage(b"one-chunk")
        self.assertIs(gate.deliver_one(), True)
        self.assertEqual(delivered, [b"one-chunk"])
        self.assertEqual(len(witness_calls), 1)

        # Drained queue is again NO-DATA: no further authority read, no abort.
        self.assertIs(gate.deliver_one(), False)
        self.assertEqual(len(witness_calls), 1)
        self.assertIs(gate.evidence["closed"], False)
        self.assertIs(gate.evidence["synthetic_abort_called"], False)

    def test_zero_revision_with_data_is_fail_closed_not_nodata(self) -> None:
        """Contrast: a staged zero-revision authority observation denies."""
        aborted: list[bool] = []
        gate = LocalDeliveryBarrier(
            epoch=1,
            read_current=lambda: LocalSnapshot(1, 0, True),
            fake_deliver=_forbidden,
            fake_abort=lambda: aborted.append(True),
        )
        gate.stage(b"must-not-escape")
        with self.assertRaises(LocalDeliveryDenied):
            gate.deliver_one()
        self.assertEqual(aborted, [True])
        self.assertIs(gate.evidence["closed"], True)
        self.assertEqual(gate.evidence["queued"], 0)
        self.assertIs(gate.evidence["possibly_accepted"], False)


if __name__ == "__main__":
    unittest.main()
