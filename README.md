# LinkForge - URL Shortener API

FastAPI + SQLAlchemy service with JWT auth, an in-process LRU/TTL cache, indexed lookups, write-behind click counting, tests, Docker and CI.

## Architecture
```mermaid
flowchart LR
  C[Client] -->|GET /code| R[Redirect handler]
  R -->|1. lookup| K[(LRU+TTL cache)]
  K -- miss --> D[(SQLite: links, unique index on code)]
  D -->|fill| K
  R -->|2. count click| B[Click buffer]
  B -- "every 100 hits / on stats read / on shutdown" --> D
  C -->|JWT| A[Auth + CRUD endpoints] --> D
  A -->|delete: invalidate| K
```

## Endpoints
`POST /auth/register`, `POST /auth/login` (JWT), `POST /urls` (optional alias, expiry), `GET /urls` (paginated), `GET /urls/{code}` (stats), `DELETE /urls/{code}`, `GET /{code}` (307 redirect, 410 if expired), `GET /health`.

## Run
```bash
pip install -r requirements-dev.txt
pytest --cov=app --cov-report=term-missing          # 23 tests
SECRET_KEY=change-me uvicorn app.main:create_app --factory
python benchmark.py                                  # cache ON vs OFF
# or:  SECRET_KEY=change-me docker compose up --build
```

## Design decisions and trade-offs
- **Indexes:** unique index on `links.code` for the redirect hot path; composite `(owner_id, created_at)` for "my newest links". A test asserts via `EXPLAIN QUERY PLAN` that both queries use indexes (no table scan).
- **Cache:** thread-safe LRU with TTL. Deleting a link invalidates the entry; expiry is re-checked on every hit so a cached link can never outlive its `expires_at`. Trade-off: it is per-process; with several workers you would move it to Redis.
- **Write-behind clicks:** counts are buffered and flushed in batches instead of one DB write per redirect. Trade-off: counts can lag until the next flush, and an abrupt crash can lose up to 99 buffered clicks; stats reads and shutdown force a flush.
- **Random 7-char codes + retry on collision** (62^7 space) instead of sequential IDs, so codes are not enumerable.
- **Ownership checks return 404, not 403**, so users cannot probe other users' codes.
- **Passwords:** salted PBKDF2-HMAC-SHA256 (100k iterations), constant-time compare. JWT HS256, 60 min expiry.

## Results (measured)
- **Tests:** 23 unit + integration tests, 100% statement coverage (`pytest --cov`).
- **Benchmark** (`benchmark_results.txt`; local, single worker, SQLite, 10k links, 16 concurrent clients, 90% hot-set traffic, 3 runs): cache cut median redirect latency 35-39% (about 16.5 ms to about 10.5 ms) and raised throughput 16-32% (about 640 to 740-844 req/s). Absolute numbers depend on hardware and include Python client overhead.

## Known limitations
SQLite and a per-process cache (single-node); no rate limiting; no refresh tokens.
