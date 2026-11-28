"""Write-behind click counter: batches increments to avoid one DB write per redirect."""
import threading

from sqlalchemy import update

from .models import Link


class ClickBuffer:
    def __init__(self, sessionmaker, threshold: int = 100):
        self._sm, self._threshold = sessionmaker, threshold
        self._counts: dict[str, int] = {}
        self._pending = 0
        self._lock = threading.Lock()

    def hit(self, code: str) -> None:
        with self._lock:
            self._counts[code] = self._counts.get(code, 0) + 1
            self._pending += 1
            if self._pending < self._threshold:
                return
            batch, self._counts, self._pending = self._counts, {}, 0
        self._write(batch)

    def flush(self) -> None:
        with self._lock:
            batch, self._counts, self._pending = self._counts, {}, 0
        if batch:
            self._write(batch)

    def _write(self, batch: dict[str, int]) -> None:
        with self._sm() as db:
            for code, n in batch.items():
                db.execute(update(Link).where(Link.code == code).values(clicks=Link.clicks + n))
            db.commit()
