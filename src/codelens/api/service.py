"""Application service: the use cases the API exposes, independent of HTTP.

Routes translate HTTP to these calls and back; this class owns the rules
(validate sources early, run analyses, record failures).
"""

from __future__ import annotations

import logging
import os
import socket
import threading
from collections.abc import Callable

from codelens.analyzer import ProjectAnalyzer
from codelens.api.settings import Settings
from codelens.compare import ReportComparison, compare_reports
from codelens.sources import (
    SourceError,
    is_git_url,
    prepare_source,
    project_name_for,
    resolve_local_path,
    validate_git_url,
)
from codelens.storage import (
    AnalysisRecord,
    AnalysisStatus,
    LeaseLostError,
    NotFoundError,
    Project,
    Repository,
)

log = logging.getLogger("codelens.service")


def default_worker_id(kind: str) -> str:
    return f"{kind}-{socket.gethostname()}-{os.getpid()}-{threading.get_ident()}"


class LeaseKeeper:
    """Renews an analysis lease in a background thread while work is in progress.

    The lease is what lets other workers recover a job if this process dies, so
    it must be refreshed well before it expires (every third of its length).
    """

    def __init__(
        self, repo: Repository, analysis_id: int, worker_id: str, lease_seconds: float
    ) -> None:
        self.repo, self.analysis_id, self.worker_id = repo, analysis_id, worker_id
        self.lease_seconds = lease_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"lease-{analysis_id}", daemon=True)
        self.lost = False

    def _run(self) -> None:
        while not self._stop.wait(self.lease_seconds / 3):
            try:
                if not self.repo.renew_lease(self.analysis_id, self.worker_id, self.lease_seconds):
                    self.lost = True
                    log.warning("analysis %s: lease could not be renewed", self.analysis_id)
                    return
            except Exception:  # a transient DB error must not kill the heartbeat
                log.exception("analysis %s: lease renewal failed", self.analysis_id)

    def __enter__(self) -> LeaseKeeper:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join()


class ConflictError(Exception):
    """The request is valid but the resource is not in a state that allows it."""


class AnalysisService:
    def __init__(
        self,
        repository: Repository,
        settings: Settings,
        analyzer_factory: Callable[[], ProjectAnalyzer] = ProjectAnalyzer,
    ) -> None:
        self.repo = repository
        self.settings = settings
        self.analyzer_factory = analyzer_factory

    # ---- projects ---------------------------------------------------------
    def create_project(self, source: str, name: str | None = None) -> Project:
        source = source.strip()
        if is_git_url(source):
            if not self.settings.allow_git:
                raise SourceError("git sources are disabled on this server")
            validate_git_url(source)
            source_type = "git"
        else:
            source = str(resolve_local_path(source, self.settings.allowed_roots))
            source_type = "path"
        return self.repo.create_project(
            name=(name or project_name_for(source)).strip(),
            source=source,
            source_type=source_type,  # type: ignore[arg-type]
        )

    def require_project(self, project_id: int) -> Project:
        project = self.repo.get_project(project_id)
        if project is None:
            raise NotFoundError(f"project {project_id} not found")
        return project

    # ---- analyses ---------------------------------------------------------
    def start_analysis(self, project_id: int) -> AnalysisRecord:
        self.require_project(project_id)
        return self.repo.create_analysis(project_id)

    def run_analysis(self, analysis_id: int, worker_id: str | None = None) -> None:
        """Run one specific pending analysis now (inline execution mode).

        Never raises: failures are recorded on the analysis.
        """
        worker_id = worker_id or default_worker_id("inline")
        if not self.repo.claim(analysis_id, worker_id, self.settings.lease_seconds):
            return  # already taken, finished, or deleted
        self._execute(analysis_id, worker_id)

    def process_next(self, worker_id: str) -> bool:
        """Claim and run the next queued analysis (queue mode). False if the queue was empty."""
        record = self.repo.claim_next(
            worker_id, self.settings.lease_seconds, self.settings.max_attempts
        )
        if record is None:
            return False
        self._execute(record.id, worker_id)
        return True

    def _execute(self, analysis_id: int, worker_id: str) -> None:
        record = self.repo.get_analysis(analysis_id)
        project = self.repo.get_project(record.project_id) if record else None
        if project is None:
            return
        log.info("analysis %s of %s started by %s", analysis_id, project.name, worker_id)
        try:
            with LeaseKeeper(self.repo, analysis_id, worker_id, self.settings.lease_seconds):
                with prepare_source(
                    project.source,
                    allowed_roots=self.settings.allowed_roots,
                    allow_git=self.settings.allow_git,
                    workspace=self.settings.workspace,
                    clone_timeout=self.settings.clone_timeout,
                ) as source:
                    report = self.analyzer_factory().analyze(source.path)
                report.root = project.source  # not a temporary checkout path
                self.repo.save_result(
                    analysis_id, report, revision=source.revision, worker_id=worker_id
                )
            log.info("analysis %s completed", analysis_id)
        except LeaseLostError:
            # another worker reclaimed it after our lease expired; its result wins
            log.warning("analysis %s: lease lost, discarding this result", analysis_id)
        except SourceError as exc:
            self._fail(analysis_id, str(exc), worker_id)
        except Exception as exc:  # keep the worker alive; the record explains what happened
            log.exception("analysis %s failed", analysis_id)
            self._fail(analysis_id, f"{type(exc).__name__}: {exc}", worker_id)

    def _fail(self, analysis_id: int, error: str, worker_id: str) -> None:
        try:
            self.repo.mark_failed(analysis_id, error, worker_id=worker_id)
        except LeaseLostError:
            log.warning("analysis %s: lease lost before the failure was recorded", analysis_id)

    def require_completed(self, analysis_id: int) -> AnalysisRecord:
        record = self.repo.get_analysis(analysis_id)
        if record is None:
            raise NotFoundError(f"analysis {analysis_id} not found")
        if record.status is not AnalysisStatus.COMPLETED:
            raise ConflictError(f"analysis {analysis_id} is {record.status.value}, not completed")
        return record

    def compare(
        self, base_id: int, head_id: int, complexity_threshold: int = 10
    ) -> ReportComparison:
        base_record = self.require_completed(base_id)
        head_record = self.require_completed(head_id)
        if base_record.project_id != head_record.project_id:
            raise ConflictError("both analyses must belong to the same project")
        base = self.repo.get_report(base_id)
        head = self.repo.get_report(head_id)
        assert base is not None and head is not None  # completed analyses always have reports
        return compare_reports(base, head, complexity_threshold)
