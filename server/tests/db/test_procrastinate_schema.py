import procrastinate
import psycopg
from psycopg_pool import AsyncConnectionPool


def test_procrastinate_objects_live_in_public_with_alembic_version(pg):
    with psycopg.connect(pg.superuser_dsn) as conn:
        tables = conn.execute(
            "select schemaname, tablename from pg_tables"
            " where starts_with(tablename, 'procrastinate_') or tablename = 'alembic_version' order by tablename"
        ).fetchall()
        schemas = conn.execute(
            "select distinct pronamespace::regnamespace::text from pg_proc where starts_with(proname, 'procrastinate_')"
        ).fetchall()
    assert tables == [
        ("public", "alembic_version"),
        ("public", "procrastinate_events"),
        ("public", "procrastinate_jobs"),
        ("public", "procrastinate_periodic_defers"),
        ("public", "procrastinate_workers"),
    ]
    assert schemas == [("public",)]


async def test_app_rw_can_defer_and_run_a_job(pg):
    app = procrastinate.App(connector=procrastinate.PsycopgConnector())
    ran = []

    @app.task(name="probe", queue="probe")
    async def probe(x: int) -> None:
        ran.append(x)

    pool = AsyncConnectionPool(conninfo=pg.app_rw_dsn, max_size=5, open=False)
    await pool.open()
    try:
        async with app.open_async(pool=pool):
            await probe.defer_async(x=7)
            await app.run_worker_async(queues=["probe"], wait=False, install_signal_handlers=False)
    finally:
        await pool.close()
    assert ran == [7]
