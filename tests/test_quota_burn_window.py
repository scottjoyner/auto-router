from __future__ import annotations

from typing import Any

from auto_router.models import ModelConfig, ProviderConfig
from auto_router.quota import InMemoryQuotaManager, QuotaCounter


class _Clock:
    """Deterministic stand-in for ``time.time`` used by the quota manager."""

    def __init__(self, now: int) -> None:
        self.now = now

    def time(self) -> float:
        return self.now


def _provider(model: ModelConfig) -> ProviderConfig:
    return ProviderConfig(
        name="burn-window-provider",
        type="lmstudio",
        base_url="http://localhost",
        quota_class="local",
        models=[model],
    )


def test_reset_if_needed_keeps_usage_before_window_boundary() -> None:
    counter = QuotaCounter(limit=2, used=2, reset_at=100, window_seconds=60)

    counter.reset_if_needed(99)

    assert counter.used == 2
    assert counter.reset_at == 100


def test_reset_if_needed_clears_usage_at_window_boundary() -> None:
    counter = QuotaCounter(limit=2, used=2, reset_at=100, window_seconds=60)

    counter.reset_if_needed(100)

    assert counter.used == 0
    assert counter.reset_at == 160


def test_reset_if_needed_skips_elapsed_windows_without_drifting() -> None:
    # now is three windows past the original boundary; the next reset must be
    # aligned to the original schedule, not to "now + window".
    counter = QuotaCounter(limit=1, used=1, reset_at=100, window_seconds=60)

    counter.reset_if_needed(281)

    assert counter.used == 0
    assert counter.reset_at == 340  # 100 + 4 * 60, the first boundary after 281
    assert counter.reset_at > 281


def test_reset_if_needed_without_window_drops_reset_marker() -> None:
    counter = QuotaCounter(limit=5, used=5, reset_at=100)

    counter.reset_if_needed(100)

    assert counter.used == 0
    assert counter.reset_at is None


def test_reset_if_needed_without_reset_keeps_usage() -> None:
    counter = QuotaCounter(limit=5, used=3)

    counter.reset_if_needed(10_000)

    assert counter.used == 3
    assert counter.reset_at is None


def test_quota_reservation_refills_after_burn_window(monkeypatch: Any) -> None:
    clock = _Clock(now=1_000)
    monkeypatch.setattr("auto_router.quota.time", clock)
    model = ModelConfig(alias="m", provider_model="m", capabilities={"chat"}, quota={"rpm": 1})
    provider = _provider(model)
    quota = InMemoryQuotaManager()
    estimate = quota.estimate(model, {"messages": [{"role": "user", "content": "hello"}]})

    assert quota.reserve(provider, model, estimate) is True
    assert quota.reserve(provider, model, estimate) is False
    assert quota.snapshots([provider])[0].dimensions["rpm"]["remaining"] == 0

    clock.now = 1_060  # the 60s request-per-minute window has elapsed

    assert quota.reserve(provider, model, estimate) is True
    snapshot = quota.snapshots([provider])[0].dimensions["rpm"]
    assert snapshot["used"] == 1
    assert snapshot["remaining"] == 0
    assert snapshot["reset_at"] == 1_120


def test_quota_snapshot_rolls_forward_multiple_daily_windows(monkeypatch: Any) -> None:
    clock = _Clock(now=1_000)
    monkeypatch.setattr("auto_router.quota.time", clock)
    model = ModelConfig(alias="m", provider_model="m", capabilities={"chat"}, quota={"rpd": 1})
    provider = _provider(model)
    quota = InMemoryQuotaManager()
    estimate = quota.estimate(model, {"messages": [{"role": "user", "content": "hello"}]})
    assert quota.reserve(provider, model, estimate) is True

    clock.now = 1_000 + (3 * 86_400) + 1

    snapshot = quota.snapshots([provider])[0].dimensions["rpd"]
    assert snapshot["used"] == 0
    assert snapshot["remaining"] == 1
    assert snapshot["reset_at"] == 1_000 + (4 * 86_400)
    assert quota.reserve(provider, model, estimate) is True
    assert quota.reserve(provider, model, estimate) is False
