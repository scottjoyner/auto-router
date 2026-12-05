"""Opt-in exact AssistX #725 HTTP handoff integration; no network or tool effects."""
from __future__ import annotations

import asyncio

import httpx
from fastapi import FastAPI
import hashlib
import os
import sqlite3
import sys
import time
import types
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from auto_router.bound_provider_gateway import DispatchHold
from auto_router.tool_handoff_producer import canonical, digest
from auto_router.tool_handoff_publication import SignedToolPublisher
from auto_router.tool_handoff_http_client import PATH, ToolHandoffHTTPClient
from test_bound_tool_proposals import TOOL, fixture, response

SOURCE = os.getenv("ASSISTX_HANDOFF_SOURCE_DIR")
pytestmark = pytest.mark.skipif(not SOURCE, reason="explicit pinned AssistX source required")
PINNED = {
    "tool_proposal_custody": "a127774f97c9748504a81d7f1bd3ca0b140b5fb4",
    "tool_proposal_handoff": "3c888c9e9cccc83bb1dbf49c9a4780e8fc510b61",
    "tool_handoff_http": "76f2530b36278d12b12262d66223ab2de54375ee",
}


@pytest.fixture
def receiver_components(monkeypatch):
    package = "assistx_gateway_handoff_fixture"
    module = types.ModuleType(package)
    module.__path__ = []
    monkeypatch.setitem(sys.modules, package, module)
    loaded = {}
    for name, expected in PINNED.items():
        path = Path(SOURCE) / (name + ".py")
        raw = path.read_bytes()
        blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        assert blob == expected
        qualified = package + "." + name
        child = types.ModuleType(qualified)
        child.__package__ = package
        monkeypatch.setitem(sys.modules, qualified, child)
        exec(compile(raw, str(path), "exec"), child.__dict__)
        loaded[name] = child
    return loaded["tool_proposal_custody"], loaded["tool_proposal_handoff"], loaded["tool_handoff_http"]


@pytest.mark.parametrize("mode,expected_rows", [
    ("normal", 1), ("missing_evidence", 0), ("schema_mismatch", 0),
    ("lost_receipt", 1), ("receiver_revocation", 1), ("gateway_revocation", 1),
])
def test_gateway_requires_actual_http_receiver_receipt(tmp_path, receiver_components, mode, expected_rows):
    custody_module, receiver_module, http_module = receiver_components
    path = tmp_path / "custody.db"
    tmp_path.chmod(0o700)
    with sqlite3.connect(path) as conn:
        conn.executescript(custody_module.SCHEMA)
        conn.execute("INSERT INTO custody VALUES(1,'gateway-contract',0)")
    path.chmod(0o600)
    signer, reviewer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    gateway, intent, events = fixture(revoke_scope=4 if mode == "gateway_revocation" else None)
    claims = dict(task_id="task", claim_id="claim", agent_id="agent", owner_issuer="issuer",
                  owner_subject="owner", projection_generation=1, allowed_tools=["read_trace"],
                  scopes=["inference"], exp=int(time.time())+120)
    state = dict(claims, active=True, lease_expires_at_ts=claims["exp"]*1000,
                 projection_expires_at_ts=claims["exp"]*1000)
    reads = 0
    received = []

    def verify(token):
        assert token == intent.executor_token
        return dict(claims)

    def read(task):
        nonlocal reads
        assert task == claims["task_id"]
        reads += 1
        return {**state, "active": not (mode == "receiver_revocation" and reads > 1)}

    def consumed(proposal, verified):
        # A fixture checks the observed mock broker event, NOT durable witnessed spend.
        assert mode != "missing_evidence"
        assert events.count("consume") == 1 and events.count("provider") == 1
        assert proposal.binding_sha256 == intent.prepared.binding.digest
        assert proposal.inference_request_id == intent.request_id and verified == claims

    custody = custody_module.ToolProposalCustody(path, "gateway-contract", reviewer.public_key())
    receiver = receiver_module.ToolProposalHandoff(custody, producer_id="gateway",
        producer_key=signer.public_key(), approved_schema_digests={"read_trace":
            "f"*64 if mode == "schema_mismatch" else digest(canonical(TOOL))},
        verify_executor=verify, read_claim=read, assert_consumed=consumed)

    secret = "synthetic-handoff-service-credential"
    app = FastAPI()
    app.include_router(http_module.build_tool_handoff_router(receiver, service_token=secret))

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            events.append("publish")
            assert request.url.path == PATH
            async with httpx.ASGITransport(app=app) as transport:
                reply = await transport.handle_async_request(request)
                if mode == "lost_receipt":
                    await reply.aclose()
                    raise httpx.ReadTimeout("synthetic lost receipt")
                return reply

    client = ToolHandoffHTTPClient(endpoint="https://assistx.invalid" + PATH,
        service_token=secret, transport=Transport())

    async def sink(material, token):
        received.append((material, token))
        return await client(material, token)

    gateway._tool_publisher = SignedToolPublisher(authority_id="gateway-contract", producer_id="gateway",
        signer=signer, verify_executor=verify, sink=sink)
    if mode == "normal":
        assert asyncio.run(gateway.execute(intent)) == response()
        assert events[-3:] == ["publish", "current", "scope"]
    else:
        with pytest.raises(DispatchHold):
            asyncio.run(gateway.execute(intent))
    assert events.count("consume") == events.count("provider") == events.count("publish") == 1
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT proposal_digest,review_key FROM proposals").fetchall()
    assert len(rows) == expected_rows
    if expected_rows:
        material, token = received[0]
        assert rows == [(material.proposal_sha256, None)]
        # Replay the identical handoff directly; do not redispatch inference.
        with pytest.raises(Exception, match="handoff_http_outcome_unverified"):
            asyncio.run(client(material, token))
        assert events.count("provider") == 1
        with sqlite3.connect(path) as conn:
            assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone() == (1,)
