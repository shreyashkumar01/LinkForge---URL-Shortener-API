import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def app():
    return create_app("sqlite:///:memory:", secret_key="test-secret", cache_size=100, cache_ttl=60)


@pytest.fixture()
def client(app):
    with TestClient(app) as c:
        yield c


def make_user(client, name="alice", pw="password123"):
    client.post("/auth/register", json={"username": name, "password": pw})
    tok = client.post("/auth/login", json={"username": name, "password": pw}).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture()
def auth(client):
    return make_user(client)
