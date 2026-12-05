import asyncio
import os
import signal

from structlog.testing import capture_logs

from kahiye.engine.taskdump import install_task_dump


async def test_sigusr1_logs_every_task_with_its_stack():
    async def inner() -> None:
        await asyncio.Event().wait()

    async def parked() -> None:
        await inner()

    task = asyncio.create_task(parked(), name="parked-call")
    await asyncio.sleep(0)
    install_task_dump()
    try:
        with capture_logs() as logs:
            os.kill(os.getpid(), signal.SIGUSR1)
            await asyncio.sleep(0.05)
    finally:
        asyncio.get_running_loop().remove_signal_handler(signal.SIGUSR1)
        task.cancel()
    [dumped] = [log for log in logs if log["event"] == "task_dump" and log["task"] == "parked-call"]
    names = [line.rsplit(" ", 1)[-1] for line in dumped["chain"]]
    assert names[:2] == ["parked", "inner"]
