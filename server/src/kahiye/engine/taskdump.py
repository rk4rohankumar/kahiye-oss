import asyncio
import signal
from typing import Any

import structlog

logger = structlog.get_logger()


def await_chain(task: asyncio.Task[Any]) -> list[str]:
    chain: list[str] = []
    coro: Any = task.get_coro()
    while coro is not None:
        frame = getattr(coro, "cr_frame", None) or getattr(coro, "gi_frame", None) or getattr(coro, "ag_frame", None)
        if frame is None:
            chain.append(repr(coro)[:160])
            break
        chain.append(f"{frame.f_code.co_filename}:{frame.f_lineno} {frame.f_code.co_name}")
        coro = getattr(coro, "cr_await", None) or getattr(coro, "gi_yieldfrom", None) or getattr(coro, "ag_await", None)
    return chain


def dump_tasks() -> None:
    for task in asyncio.all_tasks():
        logger.info("task_dump", task=task.get_name(), chain=await_chain(task))


def install_task_dump() -> None:
    asyncio.get_running_loop().add_signal_handler(signal.SIGUSR1, dump_tasks)
