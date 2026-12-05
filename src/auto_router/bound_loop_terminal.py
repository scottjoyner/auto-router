"""Verify independently signed, exact-byte terminal evidence for a model loop.

A provider HTTP completion is not an execution attestation. This verifier
requires a pinned resource-owner key, pinned runtime generation and an
independent durable-checkpoint verifier. It does not mint credentials,
dispatch requests, infer physical slots from HTTP, or release any slot.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import time
from typing import Callable

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .bound_attempt_broker import BoundReceipt, PreparedProviderRequest
from .bound_loop_gateway import LoopTarget, OwnerTerminal

DOMAIN = b"assistx-bound-loop-terminal.v1\x00"
SHA = re.compile(r"[0-9a-f]{64}\Z")
LABEL = re.compile(r"[A-Za-z0-9_.:-]{1,256}\Z")
FIELDS = frozenset({
    "schema","authority_id","authority_generation","runtime_id",
    "runtime_generation","provider_model","artifact_sha256","request_id",
    "attempt","binding_sha256","response_sha256","execution_id","slot",
    "epoch","lease_token_sha256","witness_generation","witness_root_sha256",
    "persisted_at_ms","issued_at_ms","expires_at_ms",
})


def canonical(document: dict) -> bytes:
    return json.dumps(document,sort_keys=True,separators=(",",":"),
                      ensure_ascii=False,allow_nan=False).encode("utf-8")


@dataclass(frozen=True)
class SignedTerminal:
    document: bytes
    signature: bytes


class BoundLoopTerminalVerifier:
    def __init__(self, *, authority_id: str, authority_generation: int,
                 runtime_id: str, runtime_generation: int,
                 owner_key: Ed25519PublicKey, verify_checkpoint: Callable,
                 clock_ms=None):
        if (not isinstance(authority_id,str) or not LABEL.fullmatch(authority_id)
                or not isinstance(runtime_id,str) or not LABEL.fullmatch(runtime_id)
                or any(type(v) is not int or v<1 for v in
                       (authority_generation,runtime_generation))
                or not isinstance(owner_key,Ed25519PublicKey)
                or not callable(verify_checkpoint)):
            raise ValueError("independent terminal authority unavailable")
        self.authority_id=authority_id
        self.authority_generation=authority_generation
        self.runtime_id=runtime_id
        self.runtime_generation=runtime_generation
        self.owner_key=owner_key
        self.verify_checkpoint=verify_checkpoint
        self.clock_ms=clock_ms or (lambda:int(time.time()*1000))

    def __call__(self, target, prepared, reserved, terminal) -> bool:
        try:
            if (not isinstance(target,LoopTarget)
                    or not isinstance(prepared,PreparedProviderRequest)
                    or not isinstance(reserved,BoundReceipt)
                    or not isinstance(terminal,OwnerTerminal)
                    or not isinstance(terminal.consumed,BoundReceipt)
                    or not isinstance(terminal.attestation,SignedTerminal)):
                return False
            proof=terminal.attestation
            if (type(proof.document) is not bytes or not 0<len(proof.document)<=4096
                    or type(proof.signature) is not bytes or len(proof.signature)!=64
                    or type(terminal.response_bytes) is not bytes
                    or not 0<len(terminal.response_bytes)<=2*1024*1024):
                return False
            self.owner_key.verify(proof.signature,DOMAIN+proof.document)
            doc=json.loads(proof.document)
            if not isinstance(doc,dict) or set(doc)!=FIELDS or canonical(doc)!=proof.document:
                return False
            if (doc["schema"]!="assistx-bound-loop-terminal.v1"
                    or doc["authority_id"]!=self.authority_id
                    or doc["authority_generation"]!=self.authority_generation
                    or doc["runtime_generation"]!=self.runtime_generation
                    or doc["runtime_id"]!=self.runtime_id or target.runtime_id!=self.runtime_id
                    or prepared.binding.runtime_id!=target.runtime_id
                    or prepared.binding.provider_model!=target.provider_model
                    or prepared.binding.artifact_sha256!=target.artifact_sha256
                    or prepared.binding.route!="chat_completions"
                    or doc["provider_model"]!=target.provider_model
                    or doc["artifact_sha256"]!=target.artifact_sha256
                    or reserved.status!="reserved" or terminal.consumed.status!="consumed"
                    or reserved.dispatch_authorized is not False
                    or terminal.consumed.dispatch_authorized is not False
                    or doc["request_id"]!=reserved.request_id
                    or not re.fullmatch(r"loop:[0-9a-f]{64}",reserved.request_id)
                    or terminal.consumed.request_id!=reserved.request_id
                    or doc["attempt"]!=reserved.attempt or terminal.consumed.attempt!=reserved.attempt
                    or doc["binding_sha256"]!=prepared.binding.digest
                    or reserved.binding_sha256!=prepared.binding.digest
                    or terminal.consumed.binding_sha256!=prepared.binding.digest
                    or doc["response_sha256"]!=hashlib.sha256(terminal.response_bytes).hexdigest()):
                return False
            if any(type(doc[k]) is not int or doc[k]<1 for k in
                   ("authority_generation","runtime_generation","attempt","epoch",
                    "witness_generation","persisted_at_ms","issued_at_ms","expires_at_ms")):
                return False
            if (type(reserved.attempt) is not int or type(terminal.consumed.attempt) is not int
                    or not 1<=doc["attempt"]<=100000
                    or type(doc["slot"]) is not int or not 0<=doc["slot"]<16
                    or not 1<=doc["epoch"]<2**63
                    or not isinstance(doc["execution_id"],str)
                    or not re.fullmatch(r"[0-9a-f]{32}",doc["execution_id"])
                    or any(not isinstance(doc[k],str) or not SHA.fullmatch(doc[k])
                           for k in ("artifact_sha256","binding_sha256","response_sha256",
                                     "lease_token_sha256","witness_root_sha256"))):
                return False
            now=self.clock_ms()
            if (type(now) is not int or not
                    0<doc["persisted_at_ms"]<=doc["issued_at_ms"]<=now<doc["expires_at_ms"]
                    or now-doc["persisted_at_ms"]>30000
                    or not 0<doc["expires_at_ms"]-doc["issued_at_ms"]<=15000):
                return False
            # Independent witness must verify the same immutable signed
            # document, not merely a generation number or a truthy object.
            if self.verify_checkpoint(proof.document) is not True:
                return False
            after=self.clock_ms()
            return type(after) is int and now<=after<doc["expires_at_ms"] and after-now<=2000
        except Exception:
            return False
