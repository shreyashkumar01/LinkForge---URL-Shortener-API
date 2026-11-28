"""Redirect benchmark against a real uvicorn process: cache ON vs OFF.
Usage: python benchmark.py   (spawns its own server on 127.0.0.1:8765)"""
import os, random, statistics, subprocess, sys, tempfile, threading, time
import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.models import Base, Link, User
from app.security import generate_code

N_LINKS, HOT, REQUESTS, THREADS, PORT = 10_000, 500, 4000, 16, 8765


def seed(db_url):
    eng = create_engine(db_url); Base.metadata.create_all(eng)
    with sessionmaker(eng)() as s:
        s.add(User(username="bench", password_hash="x")); s.flush()
        codes = [generate_code(8) for _ in range(N_LINKS)]
        s.add_all(Link(code=c, target_url=f"https://example.com/{i}", owner_id=1) for i, c in enumerate(codes))
        s.commit()
    return codes


def run(cache_size, db_url, codes):
    env = {**os.environ, "DATABASE_URL": db_url, "CACHE_SIZE": str(cache_size)}
    srv = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory",
                            "--port", str(PORT), "--log-level", "error"], env=env)
    try:
        for _ in range(50):
            try: httpx.get(f"http://127.0.0.1:{PORT}/health"); break
            except Exception: time.sleep(0.2)
        rng = random.Random(1)
        hot = codes[:HOT]
        # 90% of traffic to the hot set, 10% to the long tail
        seq = [rng.choice(hot) if rng.random() < 0.9 else rng.choice(codes) for _ in range(REQUESTS)]
        lat, lock = [], threading.Lock()
        def worker(chunk):
            with httpx.Client(base_url=f"http://127.0.0.1:{PORT}") as c:
                local = []
                for code in chunk:
                    t = time.perf_counter(); r = c.get(f"/{code}", follow_redirects=False)
                    local.append((time.perf_counter() - t) * 1000); assert r.status_code == 307
            with lock: lat.extend(local)
        chunks = [seq[i::THREADS] for i in range(THREADS)]
        t0 = time.perf_counter()
        ts = [threading.Thread(target=worker, args=(c,)) for c in chunks]
        [t.start() for t in ts]; [t.join() for t in ts]
        dur = time.perf_counter() - t0
        lat.sort()
        return dict(rps=REQUESTS / dur, p50=statistics.median(lat), p95=lat[int(.95 * len(lat))], p99=lat[int(.99 * len(lat))])
    finally:
        srv.terminate(); srv.wait()


if __name__ == "__main__":
    out = {}
    for label, size in [("cache OFF", 0), ("cache ON", 10_000)]:
        tmp = tempfile.mkdtemp(); url = f"sqlite:///{tmp}/bench.db"
        codes = seed(url)
        out[label] = run(size, url, codes)
        print(f"{label:10s} | {out[label]['rps']:7.0f} req/s | p50 {out[label]['p50']:.2f} ms | p95 {out[label]['p95']:.2f} ms | p99 {out[label]['p99']:.2f} ms")
    a, b = out["cache OFF"], out["cache ON"]
    print(f"Throughput change: {100*(b['rps']/a['rps']-1):+.1f}% | p50 change: {100*(b['p50']/a['p50']-1):+.1f}%")
