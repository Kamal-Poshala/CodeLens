"""Queue worker: claims pending analyses from the database and runs them.

Run any number of these next to the API (``CODELENS_EXECUTION=queue``). They
coordinate only through the database: claims are atomic, and a crashed
worker's analysis is picked up by another one once its lease expires.
"""

from __future__ import annotations

import logging
import signal
import threading
from types import FrameType

from codelens.api.service import AnalysisService, default_worker_id
from codelens.api.settings import Settings
from codelens.storage.sql import SqlRepository

log = logging.getLogger("codelens.worker")


class Worker:
    def __init__(self, service: AnalysisService, worker_id: str | None = None) -> None:
        self.service = service
        self.worker_id = worker_id or default_worker_id("worker")
        self.stop_event = threading.Event()

    def run_once(self) -> bool:
        """Process at most one analysis. True if one was processed."""
        return self.service.process_next(self.worker_id)

    def run_until_empty(self) -> int:
        """Drain the queue, then return how many analyses were processed."""
        count = 0
        while not self.stop_event.is_set() and self.run_once():
            count += 1
        return count

    def run_forever(self) -> None:
        poll = self.service.settings.poll_interval
        log.info("worker %s started (poll every %.1fs)", self.worker_id, poll)
        while not self.stop_event.is_set():
            try:
                busy = self.run_once()
            except Exception:  # e.g. the database is briefly unreachable
                log.exception("worker %s: error while polling", self.worker_id)
                busy = False
            if not busy:
                self.stop_event.wait(poll)  # sleeps, but wakes at once on shutdown
        log.info("worker %s stopped", self.worker_id)

    def request_stop(self, signum: int | None = None, _frame: FrameType | None = None) -> None:
        # Graceful: the analysis in progress finishes, no new one is claimed.
        if signum is not None:
            log.info("worker %s: received signal %s, finishing current job", self.worker_id, signum)
        self.stop_event.set()


def run_worker(settings: Settings | None = None, once: bool = False) -> int:
    settings = settings or Settings.from_env()
    repo = SqlRepository.from_url(settings.database_url, migrate=settings.auto_migrate)
    worker = Worker(AnalysisService(repo, settings))
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, worker.request_stop)
    try:
        if once:
            processed = worker.run_until_empty()
            log.info("processed %d analyses", processed)
        else:
            worker.run_forever()
    finally:
        repo.close()
    return 0
