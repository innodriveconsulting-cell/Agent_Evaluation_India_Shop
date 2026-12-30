import base64

import psycopg
import pytest

from agent_lc.common.schemas.events import RawPayload
from agent_lc.service.rawdata import COMPRESS_MIN_BYTES, GZIP, encode, read_raw, verify
from agent_lc.service.recorder import Recorder
from fakes import SCHEMA, setup_session

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "payload",
    [
        RawPayload(source="s", content_type="application/json", body='{"a":1}'),
        RawPayload(
            source="s",
            content_type="application/json",
            body='{"q":"' + "kurta ₹ 799 " * 400 + '"}',
        ),
        RawPayload(
            source="s",
            content_type="application/octet-stream",
            encoding="base64",
            body=base64.b64encode(bytes(range(256)) * 20).decode(),
        ),
    ],
)
def test_round_trip_is_byte_exact(payload):
    encoding, body, size = encode(payload)
    assert size == len(payload.to_bytes())
    assert read_raw(encoding, body) == payload.to_bytes()
    assert verify(encoding, body, payload.sha256)
    assert (encoding == GZIP) == (size >= COMPRESS_MIN_BYTES)


def test_same_body_gives_the_same_stored_text():
    payload = RawPayload(source="s", content_type="application/json", body="x" * 5000)
    assert encode(payload) == encode(payload)
    assert len(encode(payload)[1]) < 200  # repetitive JSON compresses far below 5 KB


async def test_recorder_stores_large_bodies_compressed(db):
    conn, session, _ = await setup_session(db)
    rec = Recorder(conn, schema=SCHEMA, session_id=session.session_id, next_seq=1)
    big = RawPayload(
        source="t",
        content_type="application/json",
        body='{"products":[' + ",".join(['{"id":"P1","title":"Shirt"}'] * 300) + "]}",
    )
    ref = await rec.store_raw(big)
    assert ref == await rec.store_raw(big)  # idempotent on the original's hash
    async with await psycopg.AsyncConnection.connect(db, autocommit=True) as c:
        cur = await c.execute(
            "SELECT encoding, body, raw_bytes, sha256 FROM agent_lc_v1.x_raw_payloads "
            "WHERE ref = %s",
            (ref,),
        )
        encoding, body, raw_bytes, sha = await cur.fetchone()
    assert encoding == GZIP and raw_bytes == len(big.body) and len(body) < raw_bytes / 5
    assert read_raw(encoding, body).decode() == big.body and sha == big.sha256
