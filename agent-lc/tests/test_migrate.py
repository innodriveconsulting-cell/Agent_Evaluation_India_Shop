import psycopg
import pytest

from agent_lc.service.migrate import MigrationError, check_file, migrate

pytestmark = pytest.mark.anyio

VIEWS = ("x_sessions", "x_invocations", "x_events", "x_raw_payloads", "x_spend")


async def test_migrate_applies_once_and_views_select(empty_db):
    async with await psycopg.AsyncConnection.connect(empty_db, autocommit=True) as conn:
        assert await migrate(conn, schema="agent_lc_v1") == ["0001_base", "0002_views"]
        assert await migrate(conn, schema="agent_lc_v1") == []
        for view in VIEWS:
            cur = await conn.execute(f"SELECT * FROM agent_lc_v1.{view} LIMIT 1")
            assert await cur.fetchall() == []


async def test_changed_file_is_refused(empty_db, tmp_path):
    root = tmp_path / "sql"
    (root / "agent_lc_v1").mkdir(parents=True)
    path = root / "agent_lc_v1" / "0001_x.sql"
    path.write_text("CREATE TABLE agent_lc_v1.t (a int);\n")
    async with await psycopg.AsyncConnection.connect(empty_db, autocommit=True) as conn:
        assert await migrate(conn, schema="agent_lc_v1", root=root) == ["0001_x"]
        path.write_text("CREATE TABLE agent_lc_v1.t (a int, b int);\n")
        with pytest.raises(MigrationError, match="changed"):
            await migrate(conn, schema="agent_lc_v1", root=root)


def test_file_must_name_only_its_schema():
    check_file("a.sql", "CREATE TABLE agent_lc_v1.t ();", "agent_lc_v1")
    with pytest.raises(MigrationError, match="does not name"):
        check_file("a.sql", "CREATE TABLE obs_v1.t ();", "agent_lc_v1")
    with pytest.raises(MigrationError, match="other schemas"):
        check_file(
            "a.sql", "CREATE TABLE agent_lc_v1.t (); SELECT 1 FROM agent_v1.u;", "agent_lc_v1"
        )
