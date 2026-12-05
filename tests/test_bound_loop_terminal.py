from dataclasses import replace
import hashlib
import json
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from auto_router.bound_attempt_broker import BoundReceipt,PreparedProviderRequest
from auto_router.bound_loop_gateway import LoopTarget,OwnerTerminal
from auto_router.bound_loop_terminal import BoundLoopTerminalVerifier,SignedTerminal,canonical,DOMAIN


@pytest.fixture
def lab():
    key=Ed25519PrivateKey.generate()
    clock=[100000]
    checked=[]
    def witness(raw):
        checked.append(raw)
        return True
    target=LoopTarget("handle","alias","runtime","provider","a"*64,4096)
    prepared=PreparedProviderRequest.prepare(runtime_id="runtime",provider_model="provider",
        artifact_sha256="a"*64,route="chat_completions",payload={"model":"provider"})
    reserved=BoundReceipt("loop:"+"b"*64,1,prepared.binding.digest,"reserved")
    response=b'{"model":"provider","choices":[]}'
    doc={"schema":"assistx-bound-loop-terminal.v1","authority_id":"owner",
        "authority_generation":7,"runtime_id":"runtime","runtime_generation":9,
        "provider_model":"provider","artifact_sha256":"a"*64,
        "request_id":reserved.request_id,"attempt":1,"binding_sha256":prepared.binding.digest,
        "response_sha256":hashlib.sha256(response).hexdigest(),"execution_id":"c"*32,
        "slot":0,"epoch":3,"lease_token_sha256":"d"*64,"witness_generation":4,
        "witness_root_sha256":"e"*64,"persisted_at_ms":99000,
        "issued_at_ms":99500,"expires_at_ms":110000}
    def signed(document=doc,*,signer=key,raw=None):
        raw=canonical(document) if raw is None else raw
        return OwnerTerminal(replace(reserved,status="consumed"),response,
                             SignedTerminal(raw,signer.sign(DOMAIN+raw)))
    verify=BoundLoopTerminalVerifier(authority_id="owner",authority_generation=7,
        runtime_id="runtime",runtime_generation=9,owner_key=key.public_key(),
        verify_checkpoint=witness,clock_ms=lambda:clock[0])
    return verify,target,prepared,reserved,doc,signed,clock,checked


def test_exact_signed_terminal_requires_independent_witness(lab):
    verify,target,prepared,reserved,doc,signed,clock,checked=lab
    assert verify(target,prepared,reserved,signed()) is True
    assert checked==[canonical(doc)]
    verify.verify_checkpoint=lambda _:1
    assert verify(target,prepared,reserved,signed()) is False


@pytest.mark.parametrize("field,value",[
    ("runtime_generation",10),("authority_generation",8),("authority_generation",True),
    ("request_id","loop:"+"f"*64),("attempt",True),("attempt",2),("slot",16),
    ("epoch",0),("response_sha256","0"*64),("binding_sha256","0"*64),
    ("artifact_sha256","0"*64),("lease_token_sha256","bad"),("witness_generation",0),
    ("provider_model","different"),("persisted_at_ms",110000),("expires_at_ms",100000),
    ("issued_at_ms",100001),("unexpected","private"),
])
def test_even_signed_inconsistent_fields_rejected(lab,field,value):
    verify,target,prepared,reserved,doc,signed,clock,checked=lab
    assert verify(target,prepared,reserved,signed({**doc,field:value})) is False
    assert not checked


def test_response_substitution_forgery_and_duplicate_keys(lab):
    verify,target,prepared,reserved,doc,signed,clock,checked=lab
    terminal=signed()
    for bad in [replace(terminal,response_bytes=b"changed"),
                signed(signer=Ed25519PrivateKey.generate()),
                signed(raw=b'{"slot":0,'+canonical(doc)[1:]),
                replace(terminal,consumed=replace(terminal.consumed,status="reserved"))]:
        assert verify(target,prepared,reserved,bad) is False
    assert not checked


def test_witness_latency_or_expiry_holds(lab):
    verify,target,prepared,reserved,doc,signed,clock,checked=lab
    def slow(_):
        clock[0]+=2001
        return True
    verify.verify_checkpoint=slow
    assert verify(target,prepared,reserved,signed()) is False
    clock[0]=110000
    assert verify(target,prepared,reserved,signed()) is False
