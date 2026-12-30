"""Stdlib-only fail-closed checks for LocalDeliveryBarrier construction bounds.

No database, network, provider IO, or pytest dependency. The constructor
rejects malformed epochs and unbounded queues before any authority read or
sink callback is consulted; these checks lock that fail-closed boundary down.

Run with: python3 -m unittest <this file>
"""
from __future__ import annotations

import unittest

from research.fenced_authority.local_delivery_barrier import LocalDeliveryBarrier


def _forbidden_callback(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("constructor validation must not call a sink callback")


class ConstructorFailClosedTest(unittest.TestCase):
    def _make(self, **overrides: object) -> LocalDeliveryBarrier:
        options: dict[str, object] = {
            "epoch": 1,
            "read_current": _forbidden_callback,
            "fake_deliver": _forbidden_callback,
            "fake_abort": _forbidden_callback,
        }
        options.update(overrides)
        return LocalDeliveryBarrier(**options)  # type: ignore[arg-type]

    def test_valid_bounds_construct_without_touching_callbacks(self) -> None:
        low = self._make(epoch=1, max_queue=1)
        high = self._make(epoch=2**63 - 1, max_queue=16)
        self.assertEqual(low.evidence["queued"], 0)
        self.assertEqual(high.evidence["provider_calls"], 0)

    def test_malformed_epoch_is_rejected_before_any_io(self) -> None:
        for bad in (0, -1, True, False, 1.0, "1", None):
            with self.subTest(epoch=bad), self.assertRaises(ValueError):
                self._make(epoch=bad)

    def test_unbounded_or_noninteger_queue_is_rejected(self) -> None:
        for bad in (0, -1, 17, 100, True, 4.0, "4", None):
            with self.subTest(max_queue=bad), self.assertRaises(ValueError):
                self._make(max_queue=bad)


if __name__ == "__main__":
    unittest.main()
