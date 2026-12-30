import pytest

from agent_lc.common.schemas.events import RawPayload
from agent_lc.service.events import AgentEvent, Author, EventType
from agent_lc.service.recorder import Recorder
from fakes import SCHEMA, setup_session

pytestmark = pytest.mark.anyio


async def test_identical_rewrite_is_a_noop_and_a_different_one_raises(db):
    conn, session, _ = await setup_session(db)
    cur = await conn.execute(
        "INSERT INTO agent_lc_v1.invocations (invocation_id, session_id, turn_no) "
        "VALUES ('inv-1', %s, 1)",
        (session.session_id,),
    )
    rec = Recorder(conn, schema=SCHEMA, session_id=session.session_id, next_seq=1)
    event = await rec.emit(
        EventType.AGENT_MESSAGE,
        {"text": "hi"},
        invocation_id="inv-1",
        turn=1,
        step=1,
        author=Author.AGENT,
    )
    assert await rec.write(event) is False
    changed = AgentEvent.model_validate({**event.model_dump(), "payload": {"text": "other"}})
    with pytest.raises(ValueError, match="other content"):
        await rec.write(changed)
    cur = await conn.execute("SELECT count(*) FROM agent_lc_v1.events WHERE seq = 1")
    assert (await cur.fetchone())[0] == 1
    cur = await conn.execute(
        "SELECT next_seq FROM agent_lc_v1.sessions WHERE session_id = %s", (session.session_id,)
    )
    assert (await cur.fetchone())[0] == 2


async def test_raw_payloads_are_keyed_by_content(db):
    conn, session, _ = await setup_session(db)
    rec = Recorder(conn, schema=SCHEMA, session_id=session.session_id, next_seq=1)
    payload = RawPayload(source="x", content_type="application/json", body='{"a":1}')
    first = await rec.store_raw(payload)
    assert first == await rec.store_raw(payload)
    assert first == f"raw:{session.session_id}:{payload.sha256}"
