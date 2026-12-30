from application import cache


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.ttls = {}
    def ping(self):
        return True
    def get(self, key):
        return self.values.get(key)
    def setex(self, key, ttl, value):
        self.values[key] = value
        self.ttls[key] = ttl
    def delete(self, key):
        self.values.pop(key, None)


def test_json_cache_round_trip_ttl_and_invalidation():
    redis = FakeRedis()
    cache.reset_for_tests(redis)
    try:
        assert cache.get_json('directory') is None
        assert cache.set_json('directory', [{'parking_id': 'PARK-001'}], 30)
        assert cache.get_json('directory') == [{'parking_id': 'PARK-001'}]
        assert redis.ttls['directory'] == 30
        cache.delete('directory')
        assert cache.get_json('directory') is None
    finally:
        cache.reset_for_tests(None)


def test_cache_failures_are_non_fatal():
    class BrokenRedis:
        def get(self, key):
            raise OSError('offline')
        def setex(self, *args):
            raise OSError('offline')
        def delete(self, *args):
            raise OSError('offline')
    cache.reset_for_tests(BrokenRedis())
    try:
        assert cache.get_json('directory') is None
        assert cache.set_json('directory', [], 30) is False
        cache.delete('directory')
    finally:
        cache.reset_for_tests(None)


def test_redis_connection_failure_recovers_after_backoff(monkeypatch):
    import sys
    import types
    from application import cache

    class Client:
        def ping(self):
            return True
        def get(self, key):
            return '{"ok":true}'

    calls = {"count": 0}
    class RedisFactory:
        @staticmethod
        def from_url(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                class Offline:
                    def ping(self):
                        raise OSError("redis unavailable")
                return Offline()
            return Client()

    monkeypatch.setitem(sys.modules, "redis", types.SimpleNamespace(Redis=RedisFactory))
    monkeypatch.setenv("PARKFLOW_CACHE_REDIS_URL", "redis://127.0.0.1:6379/0")
    monkeypatch.setenv("PARKFLOW_CACHE_RETRY_SECONDS", "1")
    cache.reset_for_tests(None)
    try:
        assert cache.get_json("key") is None
        assert calls["count"] == 1
        import time
        time.sleep(1.05)
        assert cache.get_json("key") == {"ok": True}
        assert calls["count"] == 2
    finally:
        cache.reset_for_tests(None)


def test_invalid_redis_retry_setting_does_not_break_fail_open(monkeypatch):
    from application import cache
    monkeypatch.setenv("PARKFLOW_CACHE_REDIS_URL", "redis://127.0.0.1:1/0")
    monkeypatch.setenv("PARKFLOW_CACHE_RETRY_SECONDS", "not-a-number")
    cache.reset_for_tests()
    assert cache.get_json("test:key") is None
    assert cache.set_json("test:key", {"ok": True}) is False
