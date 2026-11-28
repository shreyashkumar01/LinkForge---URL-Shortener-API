from app.cache import TTLCache
from app import security
from app.clicks import ClickBuffer


def test_cache_hit_miss_and_stats():
    c = TTLCache(maxsize=2, ttl=10)
    assert c.get("a") is None
    c.set("a", 1)
    assert c.get("a") == 1
    assert (c.hits, c.misses) == (1, 1)


def test_cache_lru_eviction():
    c = TTLCache(maxsize=2, ttl=10)
    c.set("a", 1); c.set("b", 2)
    c.get("a")            # a is now most recently used
    c.set("c", 3)         # evicts b
    assert c.get("b") is None and c.get("a") == 1 and c.get("c") == 3
    assert len(c) == 2


def test_cache_ttl_expiry():
    now = [0.0]
    c = TTLCache(maxsize=5, ttl=5, clock=lambda: now[0])
    c.set("a", 1)
    now[0] = 4.9
    assert c.get("a") == 1
    now[0] = 5.0
    assert c.get("a") is None


def test_cache_invalidate_and_disabled():
    c = TTLCache(maxsize=5, ttl=5)
    c.set("a", 1); c.invalidate("a"); c.invalidate("missing")
    assert c.get("a") is None
    off = TTLCache(maxsize=0)
    off.set("a", 1)
    assert off.get("a") is None


def test_password_hash_roundtrip():
    h = security.hash_password("s3cretpass")
    assert security.verify_password("s3cretpass", h)
    assert not security.verify_password("wrong", h)
    assert not security.verify_password("x", "malformed")
    assert security.hash_password("s3cretpass") != h  # unique salt


def test_token_roundtrip_and_tamper():
    t = security.create_token(7, "k")
    assert security.decode_token(t, "k") == 7
    assert security.decode_token(t, "other") is None
    assert security.decode_token("garbage", "k") is None
    assert security.decode_token(security.create_token(7, "k", minutes=-1), "k") is None


def test_generate_code():
    code = security.generate_code(9)
    assert len(code) == 9 and code.isalnum()
    assert len({security.generate_code() for _ in range(200)}) == 200


def test_click_buffer_threshold_flush(app, client, auth):
    client.post("/urls", json={"url": "https://example.com", "alias": "abc"}, headers=auth)
    buf = ClickBuffer(app.state.sessionmaker, threshold=3)
    for _ in range(3):
        buf.hit("abc")  # third hit triggers a write
    assert client.get("/urls/abc", headers=auth).json()["clicks"] == 3
