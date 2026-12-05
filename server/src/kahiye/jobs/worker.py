import asyncio

from psycopg_pool import AsyncConnectionPool

from kahiye.core.settings import Settings, SettingsError
from kahiye.jobs import PROCRASTINATE_POOL_SIZE, app
from kahiye.jobs.deps import open_job_deps

check_connection = AsyncConnectionPool.check_connection
WORKER_QUEUES = ("audio", "default", "dialer", "postcall", "reconciler", "webhooks")
URGENT_QUEUES = ("urgent",)


async def run_worker(settings: Settings) -> None:
    if settings.database_url is None:
        raise SettingsError(["KAHIYE_DATABASE_URL"])
    conninfo = settings.database_url.get_secret_value()
    async with AsyncConnectionPool(
        conninfo=conninfo, max_size=PROCRASTINATE_POOL_SIZE, open=False, check=check_connection
    ) as pool:
        async with app.open_async(pool=pool), open_job_deps(settings, app) as deps:
            context = {"deps": deps}
            urgent = asyncio.create_task(
                app.run_worker_async(
                    queues=list(URGENT_QUEUES),
                    name="urgent",
                    install_signal_handlers=False,
                    shutdown_graceful_timeout=60,
                    additional_context=context,
                )
            )
            try:
                await app.run_worker_async(
                    queues=list(WORKER_QUEUES), shutdown_graceful_timeout=60, additional_context=context
                )
            finally:
                urgent.cancel()
                await asyncio.gather(urgent, return_exceptions=True)
