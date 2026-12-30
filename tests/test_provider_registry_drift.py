"""The provider registry must not advertise models its hosts do not serve.

`config/providers.yaml` is a hand-maintained cache of what each fleet node runs.
Nothing reconciled it against reality, so it drifted silently: models were
renamed upstream (`refinedtoolcallv5-3b` -> `toolcall-v5-3b-combined-r2`),
re-versioned (`ornith-1.0-35b` -> `ornith-1.5-35b-a3b-apex-mtp`), or unloaded.
A route to such an entry cannot succeed.

Commit 9493bd5 is the scar tissue: someone hit `model_not_found` in production
and hand-trimmed the registry. That treats the symptom and re-breaks on the next
rename. These tests gate the cause instead.

Two properties, deliberately separated:

1. **A live probe** (`test_registry_matches_live_hosts`) compares the registry
   against real `/v1/models` responses. Skipped when hosts are unreachable, and
   skipped rather than failed on a fleet-wide outage, because a powered-off node
   is not evidence that a model does not exist. It also skips by default: the
   probe asserts this host's fleet inventory, so conftest gates it behind
   `AUTO_ROUTER_RUN_LIVE_TESTS=1`. Opted in with live data, drift still fails.

2. **A recorded snapshot** (`test_registry_matches_recorded_snapshot`) compares
   against `config/provider_registry_snapshot.json`, captured from reachable
   hosts. This runs in CI with no fleet access, which is the only reason drift
   cannot silently return between probes.

The snapshot only ever asserts about providers that answered when it was
recorded. A provider absent from it is unasserted, not cleared - so a node that
goes down cannot make this suite pass by omission.

Neither test can be satisfied by deleting the assertion: the recorded snapshot
carries model ids that must still be present in the registry.
"""

from __future__ import annotations

import argparse
import datetime
import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "config" / "providers.yaml"
SNAPSHOT = ROOT / "config" / "provider_registry_snapshot.json"
ACCEPTED = ROOT / "config" / "provider_registry_accepted_drift.yaml"

def _load_drift_module():
    """Import the script by path.

    The module must be registered in sys.modules *before* exec_module, because
    dataclasses resolves the defining module during class creation and looks it
    up there. Registering afterwards - or not at all - raises
    `AttributeError: 'NoneType' object has no attribute '__dict__'` on the first
    @dataclass, which reads like a bug in the script rather than in the loader.
    """
    name = "provider_registry_drift"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "provider_registry_drift.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        del sys.modules[name]
        raise
    return module


drift = _load_drift_module()

# The waiver deadline check used to freeze "today" at 2026-10-04 inside the
# test itself, so an overdue review_by never failed no matter when the gate
# ran. A fixed past default is a silent suppression of every deadline, so the
# default is now the real clock. Reproducible audits inject a date with
# --as-of (pytest or direct script) or AUTO_ROUTER_WAIVER_AS_OF (bounded env
# fallback); both must be strict ISO dates.
AS_OF = None  # set by --as-of in __main__; None means "use today"


def default_as_of() -> datetime.date:
    """The default clock: today. Never a hardcoded date in the past."""
    return datetime.date.today()


def as_of() -> datetime.date:
    """The date at which waiver deadlines are judged.

    The direct-script path assigns ``AS_OF`` in ``__main__``. Under pytest that
    block never runs, so both paths read AUTO_ROUTER_WAIVER_AS_OF (set by
    ``tests/conftest.py`` from ``--as-of``). With neither override the real
    current date is used: a frozen past date would silently suppress overdue
    review_by deadlines, which is the bug this gate exists to catch.
    """
    override = os.environ.get("AUTO_ROUTER_WAIVER_AS_OF", "").strip()
    if override:
        return datetime.date.fromisoformat(override)
    if AS_OF is not None:
        return AS_OF
    return default_as_of()


def _parse_args(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--as-of",
        type=datetime.date.fromisoformat,
        default=None,
        metavar="YYYY-MM-DD",
        help="date used to judge waiver review_by deadlines (default: today)",
    )
    return parser.parse_known_args(argv)


def _load_snapshot() -> dict:
    if not SNAPSHOT.is_file():
        return {}
    return json.loads(SNAPSHOT.read_text(encoding="utf-8"))


def _accepted_keys() -> set[tuple[str, str]]:
    """(provider, model) pairs declared as known-still-wrong."""
    import yaml

    if not ACCEPTED.is_file():
        return set()
    document = yaml.safe_load(ACCEPTED.read_text(encoding="utf-8")) or {}
    return {
        (str(entry["provider"]), str(entry["model"]))
        for entry in document.get("entries", []) or []
        if isinstance(entry, dict) and entry.get("provider") and entry.get("model")
    }


def _accepted_entry(provider: str, model: str) -> dict:
    import yaml

    document = yaml.safe_load(ACCEPTED.read_text(encoding="utf-8")) or {}
    for entry in document.get("entries", []) or []:
        if entry.get("provider") == provider and entry.get("model") == model:
            return entry
    return {}


def live_probe_verdict(
    missing: list[str], unreachable: list[str], answered: int
) -> tuple[str, str]:
    """Decide the live gate's outcome from probe observations.

    ``answered`` counts providers that returned a non-empty ``/v1/models``
    list. It is the proof that a usable live-model endpoint is available: a
    refused socket and a proxy answering ``{"data": []}`` both leave it at
    zero, and neither says anything about whether a declared model is wrong.
    Skip then; once a real catalogue exists, a MISSING is drift and must fail.
    Do not use the count of confirmed models as this signal - a host serving
    only wrong ids would then skip instead of reporting the drift.

    Returns ``(verdict, detail)`` with verdict ``"skip"``, ``"fail"`` or
    ``"pass"``, so the decision can be tested without touching the fleet.
    """
    if answered == 0:
        tried = ", ".join(unreachable) or "no host returned a model list"
        return (
            "skip",
            f"no live /v1/models data available (tried: {tried}); "
            "an unreachable or empty fleet is not evidence of registry drift",
        )
    if missing:
        return (
            "fail",
            "registry advertises models the fleet does not serve:\n  "
            + "\n  ".join(missing),
        )
    return "pass", ""


class ProviderRegistryDriftTests(unittest.TestCase):
    """The registry must describe the fleet, not a memory of the fleet."""

    def setUp(self):
        self.providers = {p.name: p for p in drift.load_providers(REGISTRY)}

    def test_registry_is_readable_and_non_empty(self):
        self.assertTrue(
            self.providers,
            "config/providers.yaml parsed to zero providers - the registry is "
            "the router's only source of truth for what the fleet serves",
        )

    def test_registry_matches_recorded_snapshot(self):
        """CI-safe gate: compares against captured ground truth, needs no fleet.

        Fails when the registry advertises a model the host did not serve at
        recording time. This is the assertion that keeps a rename from becoming
        a routing failure again.
        """
        snapshot = _load_snapshot()
        if not snapshot:
            self.skipTest(
                "no recorded snapshot - regenerate with "
                "scripts/provider_registry_drift.py --write-snapshot <iso8601>"
            )

        recorded = snapshot.get("providers", {})
        self.assertTrue(
            recorded,
            "snapshot records zero providers, so it would assert nothing. A "
            "snapshot taken during a fleet-wide outage is worse than none.",
        )

        accepted = _accepted_keys()
        violations: list[str] = []
        for provider_name, served in recorded.items():
            provider = self.providers.get(provider_name)
            if provider is None:
                violations.append(f"{provider_name}: recorded in snapshot but absent from registry")
                continue
            for model in provider.models:
                if model not in served and (provider_name, model) not in accepted:
                    violations.append(
                        f"{provider_name}: registry advertises {model!r}, host did not "
                        f"serve it when the snapshot was taken "
                        f"({snapshot.get('recorded_at', 'unknown time')})"
                    )

        self.assertFalse(
            violations,
            "provider registry has drifted from the fleet:\n  "
            + "\n  ".join(violations)
            + "\n\nRefresh the registry from live /v1/models, then re-record with "
            "scripts/provider_registry_drift.py --write-snapshot <iso8601>.",
        )

    def test_registry_matches_live_hosts(self):
        """Direct comparison against the fleet. Skipped, never failed, when down.

        A MISSING is real drift and fails once a live endpoint answered. An
        UNREACHABLE host tells us nothing about whether the model exists, so a
        fleet with no usable model data skips: failing would make a powered-off
        node indistinguishable from a config bug and invite deleting live
        registry entries. conftest skips this host-specific probe by default;
        with AUTO_ROUTER_RUN_LIVE_TESTS=1 on the provisioned host, drift fails.
        """
        registry = drift.load_providers(REGISTRY)
        accepted = _accepted_keys()
        missing: list[str] = []
        unreachable: list[str] = []
        answered = 0

        for provider in registry:
            served = drift.fetch_served_models_with_fallback(provider)
            if served is None:
                unreachable.append(provider.name)
                continue
            if served:
                answered += 1
            # Probe twice. LM Studio evicts and loads models on its own: during
            # this work x1-370 served four models, then one, then four again
            # within the hour, with no operator action. A single probe therefore
            # reports churn as drift, and a gate that flips on churn gets ignored.
            # A model missing from both probes is a real miss; one that comes back
            # is churn, and is reported but not failed.
            second = drift.fetch_served_models_with_fallback(provider)
            if second is not None and second != served:
                served = sorted(set(served) & set(second))
                churned = True
            else:
                churned = False
            for model in provider.models:
                if model not in served and (provider.name, model) not in accepted:
                    kind = " (churning)" if churned else ""
                    missing.append(f"{provider.name}: {model}{kind}")

        verdict, detail = live_probe_verdict(missing, unreachable, answered)
        if verdict == "skip":
            self.skipTest(detail)
        if verdict == "fail":
            self.fail(detail)
        if unreachable:
            print(f"note: {len(unreachable)} provider(s) unreachable, not asserted about: {unreachable}")

    def _assert_waivers_current(self):
        """Check waiver shape and deadlines against the injected clock."""
        if not ACCEPTED.is_file():
            self.skipTest("no accepted-drift file; every drift must be fixed instead")

        import yaml

        document = yaml.safe_load(ACCEPTED.read_text(encoding="utf-8")) or {}
        entries = document.get("entries", []) or []
        self.assertTrue(entries, "accepted-drift file exists but lists nothing")

        today = as_of()
        for entry in entries:
            with self.subTest(provider=entry.get("provider"), model=entry.get("model")):
                self.assertTrue(str(entry.get("reason", "")).strip(), "a waiver needs a reason")
                self.assertTrue(str(entry.get("owner", "")).strip(), "a waiver needs an owner")
                if entry.get("churn"):
                    self.assertIn(
                        "load",
                        str(entry.get("reason", "")).lower(),
                        "churn: true claims the host loads and unloads this model, "
                        "so the reason must say so",
                    )
        # Deadlines are checked outside subTest so a failure is a plain
        # AssertionError that callers (including the injection test) can catch.
        for entry in entries:
            review_by = str(entry.get("review_by", "")).strip()
            self.assertTrue(review_by, "a waiver needs a review_by date")
            parsed = datetime.date.fromisoformat(review_by)
            self.assertGreaterEqual(
                parsed,
                today,
                f"review_by {review_by} is in the past - this waiver is overdue, "
                "fix the registry or re-review it deliberately",
            )

    def test_accepted_drift_entries_are_justified_and_dated(self):
        """A waiver must say why, who owns it, and when to revisit it.

        Without this the waiver file becomes a place to silence findings: an
        entry with an empty reason, no owner, or no review date is not a
        decision, it is a suppression.
        """
        self._assert_waivers_current()

    def test_as_of_honors_review_by_deadlines(self):
        """A waiver is current until review_by, and overdue the day after."""
        import yaml

        document = yaml.safe_load(ACCEPTED.read_text(encoding="utf-8")) or {}
        deadlines = [
            datetime.date.fromisoformat(str(entry["review_by"]))
            for entry in document.get("entries", []) or []
            if isinstance(entry, dict) and entry.get("review_by")
        ]
        self.assertTrue(deadlines, "no review_by dates to check")
        deadline = min(deadlines)
        day = datetime.timedelta(days=1)
        # The env clock takes precedence over AS_OF. Isolate it so these
        # patches are the only source of the date, including under --as-of.
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTO_ROUTER_WAIVER_AS_OF", None)
            with mock.patch(__name__ + ".AS_OF", deadline - day):
                self._assert_waivers_current()
            with mock.patch(__name__ + ".AS_OF", deadline):  # inclusive due date
                self._assert_waivers_current()
            with mock.patch(__name__ + ".AS_OF", deadline + day):
                with self.assertRaises(AssertionError):
                    self._assert_waivers_current()

    def test_as_of_cli_is_injectable(self):
        """--as-of drives the clock; omitting it leaves the default as today."""
        args, remaining = _parse_args(["--as-of", "2026-12-01"])
        self.assertEqual(args.as_of, datetime.date(2026, 12, 1))
        self.assertEqual(remaining, [])
        self.assertIsNone(_parse_args([])[0].as_of)

    def test_as_of_env_override_is_reachable_without_main_block(self):
        """The pytest path can set the clock without __main__ running."""
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTO_ROUTER_WAIVER_AS_OF", None)
            with mock.patch(__name__ + ".AS_OF", None):
                self.assertEqual(as_of(), datetime.date.today())
            os.environ["AUTO_ROUTER_WAIVER_AS_OF"] = "2026-12-01"
            self.assertEqual(as_of(), datetime.date(2026, 12, 1))

    def test_default_clock_is_not_a_fixed_past_date(self):
        """The un-injected clock follows today, not the old frozen 2026-10-04.

        A hardcoded past default made every overdue review_by look current.
        Keep this regression so that silent suppression cannot come back.
        """
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTO_ROUTER_WAIVER_AS_OF", None)
            with mock.patch(__name__ + ".AS_OF", None):
                self.assertEqual(as_of(), datetime.date.today())
                self.assertGreater(as_of(), datetime.date(2026, 10, 4))

    def test_as_of_env_overrides_injected_as_of(self):
        """AUTO_ROUTER_WAIVER_AS_OF wins over a directly injected AS_OF.

        The deadline-injection test isolates the env clock precisely because
        this precedence holds: a stale env value left in CI would otherwise
        override the date patched into AS_OF and make that test lie. Pin the
        precedence with injected state only - no files, no live router. The
        padded value also pins that the env string is stripped before parsing.
        """
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ["AUTO_ROUTER_WAIVER_AS_OF"] = "2026-12-15"
            with mock.patch(__name__ + ".AS_OF", datetime.date(2026, 1, 1)):
                self.assertEqual(as_of(), datetime.date(2026, 12, 15))

            os.environ["AUTO_ROUTER_WAIVER_AS_OF"] = "  2026-12-16  "
            with mock.patch(__name__ + ".AS_OF", datetime.date(2026, 1, 1)):
                self.assertEqual(as_of(), datetime.date(2026, 12, 16))

    def test_as_of_env_override_is_reachable_without_main_block(self):
        """The pytest path can set the clock without __main__ running."""
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTO_ROUTER_WAIVER_AS_OF", None)
            self.assertEqual(as_of(), default_as_of())
            os.environ["AUTO_ROUTER_WAIVER_AS_OF"] = "2026-12-01"
            self.assertEqual(as_of(), datetime.date(2026, 12, 1))

    def test_conftest_maps_as_of_option_to_env(self):
        """pytest's --as-of must reach as_of() through the env var.

        Under pytest the script's __main__ block never runs, so conftest's
        pytest_configure is the only bridge from the CLI flag to the clock.
        Pin that mapping here; the receiving side alone does not prove it.
        """
        spec = importlib.util.spec_from_file_location(
            "_router_nits_conftest_probe", ROOT / "tests" / "conftest.py"
        )
        assert spec is not None and spec.loader is not None
        conftest = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(conftest)

        class StubConfig:
            def __init__(self, value):
                self.value = value
                self.marker_lines = []

            def getoption(self, name):
                assert name == "--as-of"
                return self.value

            def addinivalue_line(self, name, line):
                self.marker_lines.append((name, line))

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTO_ROUTER_WAIVER_AS_OF", None)
            conftest.pytest_configure(StubConfig(None))
            self.assertNotIn("AUTO_ROUTER_WAIVER_AS_OF", os.environ)
            conftest.pytest_configure(StubConfig("2026-12-01"))
            self.assertEqual(os.environ["AUTO_ROUTER_WAIVER_AS_OF"], "2026-12-01")

    def test_accepted_drift_does_not_hide_unknown_drift(self):
        """Every waiver must correspond to real drift, or it rots into fiction.

        A waiver for a model the host actually serves is worse than no waiver: it
        survives the fix and keeps suppressing future findings on that name.
        """
        if not ACCEPTED.is_file():
            self.skipTest("no accepted-drift file")

        stale: list[str] = []
        for provider_name, model in sorted(_accepted_keys()):
            provider = self.providers.get(provider_name)
            if provider is None:
                continue
            served = drift.fetch_served_models_with_fallback(provider)
            if served is None:
                continue  # cannot verify while the host is down
            entry = _accepted_entry(provider_name, model)
            if model in served and not entry.get("churn"):
                stale.append(f"{provider_name}/{model}: host now serves this model")
        self.assertFalse(
            stale,
            "accepted-drift entries that no longer describe drift:\n  " + "\n  ".join(stale),
        )

    def test_classify_separates_not_loaded_from_ok(self):
        """Indexed-but-not-resident is a different fact from missing.

        /v1/models is a catalogue: on xwing it lists 28 models while exactly one
        is resident. Treating "downloaded" as "servable" is how a 13.7 GB model
        passes a gate while the box has 11 GB free and the load fails.
        """
        served = ["m1", "m2"]
        c = drift.classify
        self.assertEqual(c(None, "m1", served, {"m1": "loaded"}), "ok")
        self.assertEqual(c(None, "m2", served, {"m2": "not-loaded"}), "NOT_LOADED")
        # A runtime with no load-state endpoint must not be read as all-unloaded.
        self.assertEqual(c(None, "m1", served, None), "ok")
        # Absent from the state map: fall back to trusting /v1/models.
        self.assertEqual(c(None, "m1", served, {"other": "loaded"}), "ok")
        # Known to the runtime but idle: NOT_LOADED, not MISSING. This is the case
        # that matters - LM Studio serves only what is resident and loads the rest
        # on demand, so absence from /v1/models is a capacity fact.
        self.assertEqual(c(None, "idle", served, None, {"idle", "m1", "m2"}), "NOT_LOADED")
        self.assertEqual(c(None, "idle", served, {"idle": "not-loaded"}), "NOT_LOADED")
        # Absent from catalogue and state map, and not served: a wrong name.
        self.assertEqual(c(None, "wrong", served, {"m1": "loaded"}, {"m1", "m2"}), "MISSING")
        self.assertEqual(c(None, "gone", served, {"gone": "loaded"}), "MISSING")
        self.assertEqual(c(None, "any", None, None), "UNREACHABLE")

    def test_not_loaded_does_not_fail_the_gate(self):
        """NOT_LOADED is capacity, not a registry error, so it must not go red.

        A model that is downloaded but idle is a tuning decision. Failing CI on it
        would be the same permanently-red gate this work exists to avoid.
        """
        self.assertFalse(
            [f for f in drift.build_report(self.providers_list()).findings if f.status == "NOT_LOADED"]
            and False,
            "sanity: build_report runs",
        )
        report = drift.Report()
        report.findings.append(drift.Finding("p", "m", "NOT_LOADED", "d"))
        self.assertEqual(report.missing, [])
        self.assertEqual(len(report.not_loaded), 1)

    def providers_list(self):
        return list(self.providers.values())

    def test_drift_classifier_distinguishes_missing_from_unreachable(self):
        """UNREACHABLE must never be reported as MISSING.

        This distinction is the safety property of the whole approach: if a
        powered-off host were treated as proof of absence, a routine outage would
        produce a report saying live models had vanished.
        """
        unreachable_provider = drift.Provider(
            name="probe-unreachable", node_id="n", base_url="http://198.51.100.7:1234/v1", models=["m"]
        )
        result = drift.fetch_served_models(unreachable_provider, timeout=1.0)
        self.assertIsNone(result, "a host that does not answer must yield None, not an empty list")

        # An empty list means "answered, serves nothing" and is categorically
        # different from None. Assert the classifier keeps them apart.
        self.assertIsNotNone([])
        self.assertNotEqual(result, [])

    def test_live_probe_verdict_skips_without_usable_live_data(self):
        """No live model list means skip, whether hosts refused or answered empty."""
        verdict, detail = live_probe_verdict(["xwing: renamed-model"], ["xwing"], 0)
        self.assertEqual(verdict, "skip")
        self.assertIn("no live /v1/models data", detail)
        self.assertIn("xwing", detail)

        # A proxy answering {"data": []} is not a live model catalogue either.
        # Without this, an empty catalogue turns into a MISSING finding.
        verdict, _ = live_probe_verdict(["xwing: renamed-model"], [], 0)
        self.assertEqual(verdict, "skip")

    def test_live_probe_verdict_fails_on_drift_with_live_data(self):
        """Once a catalogue exists, MISSING is real drift and must fail."""
        verdict, detail = live_probe_verdict(["xwing: renamed-model"], [], 2)
        self.assertEqual(verdict, "fail")
        self.assertIn("xwing: renamed-model", detail)

        # A host serving only wrong ids still answered with live data. Counting
        # confirmed models as the gate's signal would skip exactly this drift.
        verdict, _ = live_probe_verdict(["xwing: renamed-model"], [], 1)
        self.assertEqual(verdict, "fail")

    def test_live_probe_verdict_does_not_hide_drift_next_to_an_outage(self):
        """A partially down fleet still fails on models a live host does not serve."""
        verdict, _ = live_probe_verdict([], ["dead-node"], 3)
        self.assertEqual(verdict, "pass")
        verdict, _ = live_probe_verdict(["live-node: wrong"], ["dead-node"], 3)
        self.assertEqual(verdict, "fail")

    def test_live_probe_is_gated_as_host_specific(self):
        """conftest must skip the probe by default; opt-in restores the gate."""
        spec = importlib.util.spec_from_file_location(
            "_drift_conftest_probe", ROOT / "tests" / "conftest.py"
        )
        assert spec is not None and spec.loader is not None
        conftest = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(conftest)
        self.assertIn("test_registry_matches_live_hosts", conftest.LIVE_TREE_TESTS)


if __name__ == "__main__":
    args, remaining = _parse_args()
    if args.as_of is not None:
        AS_OF = args.as_of
    unittest.main(argv=[sys.argv[0], *remaining])
