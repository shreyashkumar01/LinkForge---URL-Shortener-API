from datetime import timedelta

from sqlalchemy import text

from tests.conftest import make_user


def create(client, auth, **body):
    body.setdefault("url", "https://example.com/page")
    return client.post("/urls", json=body, headers=auth)


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_register_login_flow(client):
    assert client.post("/auth/register", json={"username": "bob", "password": "password123"}).status_code == 201
    assert client.post("/auth/register", json={"username": "bob", "password": "password123"}).status_code == 409
    assert client.post("/auth/login", json={"username": "bob", "password": "badpassword"}).status_code == 401
    assert client.post("/auth/login", json={"username": "nobody", "password": "password123"}).status_code == 401
    assert client.post("/auth/login", json={"username": "bob", "password": "password123"}).status_code == 200


def test_validation_rejects_weak_input(client):
    assert client.post("/auth/register", json={"username": "ab", "password": "password123"}).status_code == 422
    assert client.post("/auth/register", json={"username": "okname", "password": "short"}).status_code == 422


def test_auth_required(client):
    assert client.post("/urls", json={"url": "https://example.com"}).status_code == 401
    bad = {"Authorization": "Bearer nope"}
    assert client.get("/urls", headers=bad).status_code == 401


def test_create_and_redirect(client, auth):
    r = create(client, auth)
    assert r.status_code == 201
    code = r.json()["code"]
    assert len(code) == 7
    res = client.get(f"/{code}", follow_redirects=False)
    assert res.status_code == 307 and res.headers["location"] == "https://example.com/page"


def test_custom_alias_conflict_and_reserved(client, auth):
    assert create(client, auth, alias="my-link").json()["code"] == "my-link"
    assert create(client, auth, alias="my-link").status_code == 409
    assert create(client, auth, alias="docs").status_code == 422
    assert create(client, auth, alias="a b").status_code == 422


def test_invalid_url_rejected(client, auth):
    assert create(client, auth, url="not-a-url").status_code == 422
    assert create(client, auth, url="javascript:alert(1)").status_code == 422


def test_unknown_code_404(client):
    assert client.get("/doesnotexist").status_code == 404


def test_expiry(app, client, auth):
    code = create(client, auth, expires_in_seconds=60).json()["code"]
    assert client.get(f"/{code}", follow_redirects=False).status_code == 307
    app.state.now = lambda: __import__("app.models", fromlist=["utcnow"]).utcnow() + timedelta(seconds=120)
    assert client.get(f"/{code}", follow_redirects=False).status_code == 410  # served from cache, still checked


def test_cache_used_on_second_redirect(app, client, auth):
    code = create(client, auth).json()["code"]
    client.get(f"/{code}", follow_redirects=False)
    client.get(f"/{code}", follow_redirects=False)
    assert app.state.cache.hits == 1 and app.state.cache.misses == 1


def test_click_counts_in_stats(client, auth):
    code = create(client, auth).json()["code"]
    for _ in range(5):
        client.get(f"/{code}", follow_redirects=False)
    assert client.get(f"/urls/{code}", headers=auth).json()["clicks"] == 5


def test_list_pagination_and_order(client, auth):
    for i in range(5):
        create(client, auth, alias=f"link-{i}")
    page = client.get("/urls?limit=2&offset=0", headers=auth).json()
    assert page["total"] == 5 and [x["code"] for x in page["items"]] == ["link-4", "link-3"]
    page2 = client.get("/urls?limit=2&offset=4", headers=auth).json()
    assert [x["code"] for x in page2["items"]] == ["link-0"]
    assert client.get("/urls?limit=1000", headers=auth).status_code == 422


def test_ownership_isolation(client, auth):
    code = create(client, auth).json()["code"]
    other = make_user(client, "mallory")
    assert client.get(f"/urls/{code}", headers=other).status_code == 404
    assert client.delete(f"/urls/{code}", headers=other).status_code == 404
    assert client.get("/urls", headers=other).json()["total"] == 0


def test_delete_invalidates_cache(client, auth):
    code = create(client, auth).json()["code"]
    assert client.get(f"/{code}", follow_redirects=False).status_code == 307  # warms cache
    assert client.delete(f"/urls/{code}", headers=auth).status_code == 204
    assert client.get(f"/{code}", follow_redirects=False).status_code == 404
    assert client.get(f"/urls/{code}", headers=auth).status_code == 404


def test_lookup_queries_use_indexes(app):
    with app.state.engine.connect() as c:
        plan1 = c.execute(text("EXPLAIN QUERY PLAN SELECT * FROM links WHERE code='x'")).fetchall()
        plan2 = c.execute(text(
            "EXPLAIN QUERY PLAN SELECT * FROM links WHERE owner_id=1 ORDER BY created_at DESC")).fetchall()
    assert "USING INDEX" in str(plan1).upper() and "SCAN" not in str(plan1).upper()
    assert "ix_links_owner_created" in str(plan2)
