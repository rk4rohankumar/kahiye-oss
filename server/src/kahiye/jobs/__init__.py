from typing import Any

import procrastinate
from procrastinate.exceptions import AlreadyEnqueued
from procrastinate.tasks import configure_task

PROCRASTINATE_POOL_SIZE = 5

app = procrastinate.App(connector=procrastinate.PsycopgConnector(), import_paths=[])


async def defer(
    jobs: procrastinate.App, name: str, *, queueing_lock: str, queue: str | None = None, **task_kwargs: Any
) -> None:
    deferrer = configure_task(
        name=name, job_manager=jobs.job_manager, queue=queue or jobs.tasks[name].queue, queueing_lock=queueing_lock
    )
    try:
        await deferrer.defer_async(**task_kwargs)
    except AlreadyEnqueued:
        pass


from kahiye.jobs import alerts, audio, dial, postcall, reconciler, webhooks  # noqa: E402, F401
