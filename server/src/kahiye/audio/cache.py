import asyncio
from collections import OrderedDict
from collections.abc import Iterable

import structlog

from kahiye.core.storage import Storage

AUDIO_LRU_ENTRIES = 256
logger = structlog.get_logger()


class AudioCache:
    def __init__(self, storage: Storage, *, max_entries: int = AUDIO_LRU_ENTRIES):
        self.storage = storage
        self.max_entries = max_entries
        self._entries: OrderedDict[str, bytes] = OrderedDict()

    async def get(self, object_key: str) -> bytes:
        if (audio := self._entries.get(object_key)) is not None:
            self._entries.move_to_end(object_key)
            return audio
        audio = await asyncio.to_thread(self.storage.get, "audio_cache", object_key)
        self._entries[object_key] = audio
        if len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)
        return audio

    async def prefetch(self, keys: Iterable[str]) -> None:
        keys = sorted(set(keys))
        results = await asyncio.gather(*(self.get(key) for key in keys), return_exceptions=True)
        for key, result in zip(keys, results, strict=True):
            if isinstance(result, Exception):
                logger.warning("audio_prefetch_failed", object_key=key, error=str(result))
