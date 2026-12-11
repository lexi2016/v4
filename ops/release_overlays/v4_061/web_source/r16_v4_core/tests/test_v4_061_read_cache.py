from v4_core.read_cache import ReadCache, resident_bytes


def test_cache_charges_resident_python_storage_and_evicts_lru():
    first = {"symbols": ["HK.00001"] * 12}
    assert resident_bytes(first, 10_000) > 850
    cache = ReadCache(budget_bytes=2950, entry_bytes=2000, max_entries=256)
    cache.put("first", first)
    cache.put("second", first)
    assert cache.get("first") is first
    cache.put("third", first)
    assert cache.get("second") is None
    assert cache.get("first") is first
    assert cache.stats()["evictions"] == 1
    assert 0 < cache.stats()["bytes"] <= 2950


def test_cache_rejects_oversized_entry_invalidates_old_identity_and_can_disable(monkeypatch):
    monkeypatch.setenv("V4_READ_CACHE_PROJECTION_ENTRY_BYTES", "1024")
    cache = ReadCache.configured("PROJECTION", budget_bytes=5000, entry_bytes=4000, max_entries=16)
    cache.put("record", b"old", identity=1)
    assert cache.get("record", 2) is None
    cache.put("record", b"." * 1024, identity=2)
    assert cache.get("record", 2) is None
    stats = cache.stats()
    assert stats["bytes"] == stats["entries"] == 0
    assert stats["entry_limit_bytes"] == 1024
    assert stats["invalidations"] == stats["oversized"] == 1

    off = ReadCache(budget_bytes=0, entry_bytes=512, max_entries=10)
    off.put("record", b"new")
    assert off.get("record") is None
    assert off.stats()["disabled_admissions"] == 1
