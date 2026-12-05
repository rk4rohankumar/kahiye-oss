import procrastinate
from procrastinate.testing import InMemoryConnector

from kahiye.jobs import app as jobs_app


def locked_tasks(app: procrastinate.App) -> list[str]:
    return [task.name for task in app.tasks.values() if task.lock is not None]


def test_scan_flags_a_task_declared_with_lock():
    app = procrastinate.App(connector=InMemoryConnector())

    @app.task(name="locked", lock="x")
    def locked() -> None:
        pass

    @app.task(name="deduplicated", queueing_lock="y")
    def deduplicated() -> None:
        pass

    assert locked_tasks(app) == ["locked"]


def test_no_kahiye_task_declares_a_lock():
    assert locked_tasks(jobs_app) == []
