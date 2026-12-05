"""Opt-in contract against exact AssistX #714 components; no network or effects."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import time
import types
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from auto_router.tool_handoff_producer import build_handoff, canonical, digest

SOURCE = os.getenv("ASSISTX_HANDOFF_SOURCE_DIR")
pytestmark = pytest.mark.skipif(not SOURCE, reason="explicit pinned AssistX source required")
PINNED = {
    "tool_proposal_custody": "a127774f97c9748504a81d7f1bd3ca0b140b5fb4",
    "tool_proposal_handoff": "3c888c9e9cccc83bb1dbf49c9a4780e8fc510b61",
}


@pytest.fixture
def components(monkeypatch):
    package = "assistx_tool_handoff_contract_fixture"
    module = types.ModuleType(package)
    module.__path__ = []
    monkeypatch.setitem(sys.modules, package, module)
    loaded = {}
    for name, expected in PINNED.items():
        path = Path(SOURCE) / (name + ".py")
        raw = path.read_bytes()
        blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        assert blob == expected, f"unexpected pinned component: {name}"
        qualified = package + "." + name
        child = types.ModuleType(qualified)
        child.__package__ = package
        monkeypatch.setitem(sys.modules, qualified, child)
        exec(compile(raw, str(path), "exec"), child.__dict__)
        loaded[name] = child
    return loaded["tool_proposal_custody"], loaded["tool_proposal_handoff"]


@pytest.fixture
def lab(tmp_path, components):
    custody_module, receiver_module = components
    path = tmp_path / "custody.db"
    tmp_path.chmod(0o700)
    with sqlite3.connect(path) as conn:
        conn.executescript(custody_module.SCHEMA)
        conn.execute("INSERT INTO custody VALUES(1,'contract',0)")
    path.chmod(0o600)
    producer, reviewer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    token = "synthetic-contract-token"
    claims = dict(task_id="task", claim_id="claim", agent_id="agent", owner_issuer="issuer",
                  owner_subject="owner", projection_generation=4, allowed_tools=["read_trace"],
                  scopes=["inference"], exp=int(time.time())+120)
    state = dict(claims, active=True, lease_expires_at_ts=claims["exp"]*1000,
                 projection_expires_at_ts=claims["exp"]*1000)
    tool = {"type": "function", "function": {"name": "read_trace", "parameters": {
        "type": "object", "properties": {"label": {"type": "string"}, "limit": {"type": "integer"}},
        "required": ["label", "limit"], "additionalProperties": False}}}
    payload = {"tools": [tool]}
    response = {"model": "synthetic", "choices": [{"finish_reason": "tool_calls", "message": {
        "role": "assistant", "tool_calls": [{"id": "call1", "type": "function", "function": {
            "name": "read_trace", "arguments": '{ "limit": 2, "label": "é" }'}}]}}]}
    schema_hash = digest(canonical(tool))

    def verify(raw):
        assert raw == token
        return dict(claims)

    # This contract qualifies serialization and custody, not independent live
    # executor, schema or consumed-inference authority. Those callbacks are fixtures.
    material = build_handoff(authority_id="contract", producer_id="gateway", signer=producer,
        request_id="inference-1", binding_sha256="a"*64, executor_token=token,
        payload=payload, response=response, verify_executor=verify,
        validate_proposal=lambda p, r: None)
    proposal_fields = json.loads(material.proposal_json)
    proposal_fields["arguments_json"] = proposal_fields["arguments_json"].encode()
    proposal = custody_module.ToolProposal(**proposal_fields)
    handoff = receiver_module.SignedProposalHandoff(**json.loads(material.handoff_json),
                                                    signature=material.signature)
    assert proposal.digest == material.proposal_sha256

    def custody():
        return custody_module.ToolProposalCustody(path, "contract", reviewer.public_key())

    def consumed(candidate, verified):
        assert candidate == proposal and verified == claims

    def service(**changes):
        return receiver_module.ToolProposalHandoff(custody(), **(dict(
            producer_id="gateway", producer_key=producer.public_key(),
            approved_schema_digests={"read_trace": schema_hash}, verify_executor=verify,
            read_claim=lambda _: dict(state), assert_consumed=consumed) | changes))

    def submit(**changes):
        receiver = changes.pop("receiver", service())
        return receiver.record(**(dict(proposal=proposal, handoff=handoff, executor_token=token,
                                      response_bytes=material.response_bytes) | changes))

    def rows():
        with sqlite3.connect(path) as conn:
            return conn.execute("SELECT proposal_digest,review_key FROM proposals").fetchall()

    return types.SimpleNamespace(custody_module=custody_module, path=path, reviewer=reviewer,
        material=material, proposal=proposal, handoff=handoff, token=token, state=state,
        custody=custody, service=service, submit=submit, rows=rows)


def test_roundtrip_then_independent_review_and_reopen(lab):
    receipt = lab.submit()
    assert receipt.proposal_sha256 == lab.material.proposal_sha256
    assert receipt.execution_authorized is False
    assert lab.proposal.arguments_json == '{"label":"é","limit":2}'.encode()
    review = lab.custody_module.Review("contract", lab.proposal.digest, "review-1",
                                      int(time.time()*1000)+30_000, b"")
    signed = replace(review, signature=lab.reviewer.sign(review.message()))
    assert lab.custody().reserve(lab.proposal, signed) == lab.proposal.digest
    with pytest.raises(lab.custody_module.ToolCustodyHold):
        lab.custody().reserve(lab.proposal, signed)
    with pytest.raises(lab.custody_module.ToolCustodyHold):
        lab.submit()
    assert len(lab.rows()) == 1 and lab.rows()[0][1] is not None


@pytest.mark.parametrize("tamper", ["signature", "response", "schema", "token"])
def test_changed_material_denied(lab, tamper):
    changes = {
        "signature": {"handoff": replace(lab.handoff, signature=b"x"*64)},
        "response": {"response_bytes": lab.material.response_bytes+b" "},
        "schema": {"receiver": lab.service(approved_schema_digests={"read_trace": "f"*64})},
        "token": {"executor_token": "different-token"},
    }
    with pytest.raises(lab.custody_module.ToolCustodyHold):
        lab.submit(**changes[tamper])
    assert lab.rows() == []


def test_missing_consumed_evidence_never_records(lab):
    def unavailable(*_):
        raise OSError("synthetic private diagnostic")
    with pytest.raises(lab.custody_module.ToolCustodyHold, match="^handoff_not_verified$"):
        lab.submit(receiver=lab.service(assert_consumed=unavailable))
    assert lab.rows() == []


def test_postcommit_revocation_withholds_receipt_and_replay(lab):
    checks = 0
    def read(_):
        nonlocal checks
        checks += 1
        return {**lab.state, "active": checks == 1}
    with pytest.raises(lab.custody_module.ToolCustodyHold, match="handoff_claim_inactive"):
        lab.submit(receiver=lab.service(read_claim=read))
    assert lab.rows() == [(lab.proposal.digest, None)]
    with pytest.raises(lab.custody_module.ToolCustodyHold):
        lab.submit()


def test_concurrent_signed_delivery_exactly_one_receipt(lab):
    def one(_):
        try:
            return lab.submit().status
        except lab.custody_module.ToolCustodyHold:
            return "hold"
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(one, range(20)))
    assert results.count("recorded") == 1 and results.count("hold") == 19
    assert lab.rows() == [(lab.proposal.digest, None)]
