from structlog.testing import capture_logs

from kahiye.audio.cache import AUDIO_LRU_ENTRIES, AudioCache
from kahiye.core.settings import Settings
from kahiye.core.storage import Bucket, Storage, StorageError


class CountingStorage(Storage):
    def __init__(self, missing: frozenset[str] = frozenset()):
        super().__init__(Settings(env="test"), client=object())
        self.missing = missing
        self.gets: list[tuple[Bucket, str]] = []

    def get(self, bucket: Bucket, key: str) -> bytes:
        self.gets.append((bucket, key))
        if key in self.missing:
            raise StorageError(f"get kahiye-test-audio-cache/{key}: NoSuchKey")
        return key.encode()


async def test_audio_cache_is_an_lru_of_256():
    storage = CountingStorage()
    cache = AudioCache(storage)
    assert AUDIO_LRU_ENTRIES == cache.max_entries == 256
    for n in range(256):
        assert await cache.get(f"k{n}") == f"k{n}".encode()
    await cache.get("k0")
    await cache.get("k256")
    assert len(storage.gets) == 257
    await cache.get("k0")
    await cache.get("k1")
    assert storage.gets[-1] == ("audio_cache", "k1") and len(storage.gets) == 258


async def test_audio_cache_prefetch_ignores_missing_objects():
    storage = CountingStorage(missing=frozenset({"gone"}))
    cache = AudioCache(storage)
    with capture_logs() as logs:
        await cache.prefetch(["a", "gone", "a", "b"])
    assert sorted(key for _, key in storage.gets) == ["a", "b", "gone"]
    assert logs == [
        {
            "event": "audio_prefetch_failed",
            "object_key": "gone",
            "error": "get kahiye-test-audio-cache/gone: NoSuchKey",
            "log_level": "warning",
        }
    ]
    assert [await cache.get("a"), await cache.get("b")] == [b"a", b"b"] and len(storage.gets) == 3
