import asyncio
import httpx
from auto_router.event_outbox import EventOutbox, OutboxEvent
from auto_router.event_dispatcher import AssistXEventDispatcher
def test_late_failure_cannot_downgrade_delivered(tmp_path):
    o=EventOutbox(f"sqlite:///{tmp_path/'outbox.db'}")
    eid=o.enqueue(OutboxEvent(event_type="fixture",idempotency_key="fixture",payload={}))
    o.mark_delivered(eid)
    o.mark_failed(eid,"late transient",retry=True)
    o.mark_failed(eid,"late terminal",retry=False)
    r=o.recent()[0]
    assert r["status"]=="delivered" and r["attempts"]==0 and r["last_error"] is None
def test_late_failure_cannot_reopen_dead_letter(tmp_path):
    o=EventOutbox(f"sqlite:///{tmp_path/'outbox.db'}")
    eid=o.enqueue(OutboxEvent(event_type="fixture",idempotency_key="fixture",payload={}))
    o.mark_failed(eid,"terminal",retry=False)
    o.mark_failed(eid,"late transient",retry=True)
    r=o.recent()[0]
    assert r["status"]=="dead_letter" and r["attempts"]==1 and r["last_error"]=="terminal"
def test_ack_failure_stays_redacted(monkeypatch,tmp_path):
    o=EventOutbox(f"sqlite:///{tmp_path/'outbox.db'}")
    o.enqueue(OutboxEvent(event_type="fixture",idempotency_key="fixture",payload={}))
    async def post(*a,**kw):return httpx.Response(200,json={"accepted":True,"event_id":"SECRET_CANARY"})
    monkeypatch.setattr(httpx.AsyncClient,"post",post)
    r=asyncio.run(AssistXEventDispatcher(o,"http://fixture").dispatch_pending())[0]
    assert r.retry and "SECRET_CANARY" not in str(r.to_dict())+str(o.recent())
