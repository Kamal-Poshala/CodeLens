from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from codelens.api.app import create_app
from codelens.api.service import AnalysisService, LeaseKeeper
from codelens.api.settings import Settings
from codelens.storage import AnalysisStatus, LeaseLostError
from codelens.storage.sql import SqlRepository
from codelens.worker import Worker

MakeProject = Callable[[dict[str, str]], Path]


@pytest.fixture
def project_dir(make_project: MakeProject) -> Path:
    return make_project({"proj/a.py": "def f(x):\n    return x or 1\n"}) / "proj"


@pytest.fixture
def repo(db_url: str) -> Iterator[SqlRepository]:
    repository = SqlRepository.from_url(db_url)
    yield repository
    repository.close()


@pytest.fixture
def settings(project_dir: Path, db_url: str) -> Settings:
    return Settings(
        database_url=db_url,
        allowed_roots=(project_dir.parent.resolve(),),
        execution="queue",
        lease_seconds=60,
        max_attempts=2,
        poll_interval=0.01,
    )


def expire_lease(repo: SqlRepository, analysis_id: int) -> None:
    """Simulate a worker that died long ago."""
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import update

    from codelens.storage.sql import AnalysisRow

    with repo.engine.begin() as conn:
        conn.execute(
            update(AnalysisRow)
            .where(AnalysisRow.id == analysis_id)
            .values(lease_expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        )


def test_claim_next_takes_oldest_pending_once(repo: SqlRepository) -> None:
    project = repo.create_project("p", "/x", "path")
    first, second = repo.create_analysis(project.id), repo.create_analysis(project.id)

    claimed = repo.claim_next("w1", lease_seconds=60, max_attempts=3)
    assert claimed is not None and claimed.id == first.id
    assert claimed.status is AnalysisStatus.RUNNING
    assert claimed.worker_id == "w1" and claimed.attempts == 1

    assert repo.claim_next("w2", 60, 3).id == second.id  # type: ignore[union-attr]
    assert repo.claim_next("w3", 60, 3) is None  # nothing left


def test_expired_lease_is_reclaimed_then_given_up(repo: SqlRepository) -> None:
    project = repo.create_project("p", "/x", "path")
    analysis = repo.create_analysis(project.id)
    repo.claim_next("w1", 60, max_attempts=2)

    assert repo.claim_next("w2", 60, max_attempts=2) is None  # lease still valid
    expire_lease(repo, analysis.id)
    retried = repo.claim_next("w2", 60, max_attempts=2)
    assert retried is not None and retried.attempts == 2 and retried.worker_id == "w2"

    expire_lease(repo, analysis.id)
    assert repo.claim_next("w3", 60, max_attempts=2) is None
    final = repo.get_analysis(analysis.id)
    assert final is not None and final.status is AnalysisStatus.FAILED
    assert "gave up after 2 attempts" in (final.error or "")


def test_a_worker_that_lost_its_lease_cannot_overwrite(repo: SqlRepository) -> None:
    project = repo.create_project("p", "/x", "path")
    analysis = repo.create_analysis(project.id)
    repo.claim_next("slow", 60, 3)
    expire_lease(repo, analysis.id)
    repo.claim_next("fast", 60, 3)

    assert not repo.renew_lease(analysis.id, "slow", 60)
    assert repo.renew_lease(analysis.id, "fast", 60)
    with pytest.raises(LeaseLostError):
        repo.mark_failed(analysis.id, "late failure", worker_id="slow")
    status = repo.get_analysis(analysis.id).status  # type: ignore[union-attr]
    assert status is AnalysisStatus.RUNNING


def test_concurrent_workers_never_double_claim(tmp_path: Path, db_url: str) -> None:
    # A file database (or Postgres in CI): in-memory SQLite shares one connection.
    url = db_url if db_url != "sqlite://" else f"sqlite:///{tmp_path / 'queue.db'}"
    repo = SqlRepository.from_url(url)
    project = repo.create_project("p", "/x", "path")
    ids = {repo.create_analysis(project.id).id for _ in range(30)}

    claims: list[int] = []
    lock = threading.Lock()

    def work(name: str) -> None:
        idle_rounds = 0
        while idle_rounds < 20:
            record = repo.claim_next(name, 60, 3)
            if record is None:
                idle_rounds += 1
                time.sleep(0.005)
                continue
            with lock:
                claims.append(record.id)

    threads = [threading.Thread(target=work, args=(f"w{i}",)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    repo.close()
    assert sorted(claims) == sorted(ids)  # every analysis claimed exactly once


def test_lease_keeper_renews_and_stops(repo: SqlRepository) -> None:
    project = repo.create_project("p", "/x", "path")
    analysis = repo.create_analysis(project.id)
    repo.claim(analysis.id, "w1", lease_seconds=0.15)
    with LeaseKeeper(repo, analysis.id, "w1", lease_seconds=0.15) as keeper:
        time.sleep(0.4)  # longer than the lease: only renewals keep it alive
        assert repo.claim_next("thief", 60, 3) is None
    assert not keeper.lost


def test_queue_mode_api_only_enqueues_and_worker_runs(
    settings: Settings, project_dir: Path
) -> None:
    with TestClient(create_app(settings)) as client:
        project = client.post("/projects", json={"source": str(project_dir)}).json()
        started = client.post(f"/projects/{project['id']}/analyses").json()
        # nothing ran inside the API process
        assert client.get(f"/analyses/{started['id']}").json()["status"] == "pending"

        service: AnalysisService = client.app.state.service  # type: ignore[attr-defined]
        assert Worker(service, worker_id="test-worker").run_until_empty() == 1

        done = client.get(f"/analyses/{started['id']}").json()
        assert done["status"] == "completed", done["error"]
        assert done["summary"]["functions"] == 1


def test_worker_records_failures_and_keeps_going(
    settings: Settings, project_dir: Path, tmp_path: Path
) -> None:
    repo = SqlRepository.from_url(settings.database_url)
    service = AnalysisService(repo, settings)
    good = service.create_project(str(project_dir), name="good")
    bad_dir = project_dir.parent / "gone"
    bad_dir.mkdir()
    bad = service.create_project(str(bad_dir), name="bad")
    bad_dir.rmdir()
    bad_run, good_run = service.start_analysis(bad.id), service.start_analysis(good.id)

    worker = Worker(service)
    assert worker.run_until_empty() == 2
    assert repo.get_analysis(bad_run.id).status is AnalysisStatus.FAILED  # type: ignore[union-attr]
    assert repo.get_analysis(good_run.id).status is AnalysisStatus.COMPLETED  # type: ignore[union-attr]
    repo.close()


def test_worker_stops_gracefully(settings: Settings) -> None:
    repo = SqlRepository.from_url(settings.database_url)
    worker = Worker(AnalysisService(repo, settings))
    thread = threading.Thread(target=worker.run_forever)
    thread.start()
    worker.request_stop()
    thread.join(timeout=5)
    assert not thread.is_alive()
    repo.close()


def test_queue_mode_does_not_fail_queued_work_on_startup(
    settings: Settings, project_dir: Path
) -> None:
    repo = SqlRepository.from_url(settings.database_url)
    project = repo.create_project("p", str(project_dir), "path")
    queued = repo.create_analysis(project.id)
    with TestClient(create_app(settings, repository=repo)) as client:
        assert client.get(f"/analyses/{queued.id}").json()["status"] == "pending"
    repo.close()
