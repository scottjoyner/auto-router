"""Opt-in cross-repository contract test; no live fleet or network access.

Set ASSISTX_CONTRACT_SOURCE_DIR to the AssistX src/assistx directory at
30590d60a17d38851f5f2736ab32e7f30acf654e. Only pinned component bytes
are loaded into an isolated namespace; production package startup is excluded.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import sqlite3
import sys
import time
import types
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI

from auto_router.attempt_broker import AttemptBrokerClient, ReservationDenied, ReservationHold

SOURCE = os.getenv("ASSISTX_CONTRACT_SOURCE_DIR")
pytestmark = pytest.mark.skipif(not SOURCE, reason="explicit pinned AssistX source required")
PINNED = {
    "owner_identity": "392fa5780d5ddd450f798281b711b99512b2e692",
    "executor_security": "46e3374f5b4cec8003acd6db1859252a13d353cd",
    "inference_attempt_ledger": "fbb9236052524125adb131753a63167439c6e81c",
    "inference_attempt_broker": "aef9790e1550d525bec4d9bac463fa681daf9ee8",
}
SERVICE = "synthetic-contract-broker-service-token"
ENDPOINT = "https://broker.invalid/api/executor/attempts/reserve"


@pytest.fixture
def components(monkeypatch):
    package = "assistx_attempt_contract_fixture"
    monkeypatch.setitem(sys.modules, package, types.ModuleType(package))
    sys.modules[package].__path__ = []
    result = {}
    for name, expected in PINNED.items():
        path = Path(SOURCE) / (name + ".py")
        raw = path.read_bytes()
        if name == "executor_security":
            raw = b"".join(raw.splitlines(keepends=True)[:193])
        blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        assert blob == expected, f"unexpected pinned component: {name}"
        qualified = package + "." + name
        module = types.ModuleType(qualified)
        module.__package__ = package
        monkeypatch.setitem(sys.modules, qualified, module)
        exec(compile(raw, str(path), "exec"), module.__dict__)
        result[name] = module
    return result


@pytest.fixture
def authority(tmp_path, components):
    ledger_module = components["inference_attempt_ledger"]
    broker_module = components["inference_attempt_broker"]
    codec = components["executor_security"].ExecutorTokenCodec
    tmp_path.chmod(0o700)
    path = tmp_path / "attempts.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(ledger_module.SCHEMA)
        conn.execute("INSERT INTO authority VALUES(1,?,0)", ("contract",))
    path.chmod(0o600)
    signer = codec(private_key=Ed25519PrivateKey.generate(), key_id="contract")
    verifier = codec(public_key=signer.public_key, key_id="contract")
    grant = ledger_module.ClaimGrant(
        "task", "claim", "agent", "issuer", "owner", 4, int(time.time()*1000)+300_000, 3,
    )
    ledger = ledger_module.DurableAttemptLedger(path, "contract", verifier)
    ledger.provision(grant)
    state = dict(active=True, task_id="task", claim_id="claim", agent_id="agent",
                 owner_issuer="issuer", owner_subject="owner", projection_generation=4,
                 lease_expires_at_ts=grant.expires_at_ms,
                 projection_expires_at_ts=grant.expires_at_ms)

    def app(change=None):
        reopened = ledger_module.DurableAttemptLedger(path, "contract", verifier)
        calls = 0

        def read_claim(task_id):
            nonlocal calls
            assert task_id == "task"
            calls += 1
            result = dict(state)
            if change:
                change(result, calls)
            return result

        server = FastAPI()
        server.include_router(broker_module.build_attempt_broker(
            reopened, read_claim, service_token=SERVICE,
        ))
        return server

    def token(jti="original", **overrides):
        now = int(time.time())
        claims = dict(iss="assistx", aud=["auto-router"], iat=now, nbf=now,
                      exp=now+120, jti=jti, task_id="task", claim_id="claim",
                      agent_id="agent", owner_issuer="issuer", owner_subject="owner",
                      projection_generation=4, scopes=["inference"],
                      allowed_model_aliases=["local/model"], max_input_tokens=100,
                      max_output_tokens=20, max_attempts=2)
        claims.update(overrides)
        return signer.encode(claims)

    def spent():
        with sqlite3.connect(path) as conn:
            return conn.execute("SELECT spent FROM grants").fetchone()[0]

    return app, token, spent


def client(app, *, transport=None, service=SERVICE):
    return AttemptBrokerClient(endpoint=ENDPOINT, service_token=service,
                               transport=transport or httpx.ASGITransport(app=app))


async def reserve(router, token, request_id="request-1", **overrides):
    body = dict(executor_token=token, request_id=request_id, model="local/model",
                input_tokens=10, output_tokens=10)
    body.update(overrides)
    return await router.reserve(**body)


def test_real_broker_receipt_and_reopen_replay(authority):
    app, token, spent = authority

    async def run():
        original = token()
        receipt = await reserve(client(app()), original)
        assert receipt.attempt == 1 and receipt.dispatch_authorized is False
        with pytest.raises(ReservationDenied):
            await reserve(client(app()), original)
        assert (await reserve(client(app()), original, "request-2")).attempt == 2
        with pytest.raises(ReservationDenied):
            await reserve(client(app()), original, "request-3")
        assert (await reserve(client(app()), token("renewed"), "request-3")).attempt == 3
        with pytest.raises(ReservationDenied):
            await reserve(client(app()), token("again"), "request-4")

    asyncio.run(run())
    assert spent() == 3


class DropCommittedResponse(httpx.AsyncBaseTransport):
    def __init__(self, app):
        self.inner = httpx.ASGITransport(app=app)
        self.calls = 0

    async def handle_async_request(self, request):
        self.calls += 1
        response = await self.inner.handle_async_request(request)
        assert response.status_code == 200
        await response.aclose()
        raise httpx.ReadTimeout("synthetic response lost after commit")

    async def aclose(self):
        await self.inner.aclose()


def test_lost_committed_receipt_is_not_retried_or_refunded(authority):
    app, token, spent = authority

    async def run():
        original = token()
        drop = DropCommittedResponse(app())
        with pytest.raises(ReservationHold):
            await reserve(client(app(), transport=drop), original)
        assert drop.calls == 1 and spent() == 1
        with pytest.raises(ReservationDenied):
            await reserve(client(app()), original)
        assert spent() == 1

    asyncio.run(run())


def test_concurrent_router_clients_share_budget(authority):
    app, token, spent = authority

    async def run():
        server = app()

        async def one(index):
            try:
                return (await reserve(client(server), token(f"t{index}"), f"r{index}")).attempt
            except ReservationDenied:
                return None

        values = await asyncio.gather(*(one(i) for i in range(12)))
        assert sorted(v for v in values if v is not None) == [1, 2, 3]

    asyncio.run(run())
    assert spent() == 3


@pytest.mark.parametrize("failure", ["revoked", "unavailable"])
def test_postcommit_authority_change_has_no_successful_receipt(authority, failure):
    app, token, spent = authority

    def change(row, count):
        if count >= 2:
            if failure == "unavailable":
                raise OSError("synthetic diagnostic")
            row["active"] = False

    with pytest.raises(ReservationHold if failure == "unavailable" else ReservationDenied):
        asyncio.run(reserve(client(app(change)), token()))
    assert spent() == 1


@pytest.mark.parametrize("failure", ["wrong_service", "wrong_owner", "wrong_model"])
def test_unauthorized_request_never_spends(authority, failure):
    app, token, spent = authority
    service = SERVICE if failure != "wrong_service" else "incorrect-synthetic-broker-credential"
    value = token(**({"owner_subject": "other"} if failure == "wrong_owner" else {}))
    overrides = {"model": "local/other"} if failure == "wrong_model" else {}
    with pytest.raises(ReservationDenied):
        asyncio.run(reserve(client(app(), service=service), value, **overrides))
    assert spent() == 0
