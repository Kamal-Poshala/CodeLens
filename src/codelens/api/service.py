"""Application service: the use cases the API exposes, independent of HTTP.

Routes translate HTTP to these calls and back; this class owns the rules
(validate sources early, run analyses, record failures).
"""

from __future__ import annotations

import logging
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
    NotFoundError,
    Project,
    Repository,
)

log = logging.getLogger("codelens.api")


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

    def run_analysis(self, analysis_id: int) -> None:
        """Do the work for a pending analysis. Never raises: failures are recorded."""
        record = self.repo.get_analysis(analysis_id)
        if record is None:
            return
        project = self.repo.get_project(record.project_id)
        if project is None:
            return
        self.repo.mark_running(analysis_id)
        try:
            with prepare_source(
                project.source,
                allowed_roots=self.settings.allowed_roots,
                allow_git=self.settings.allow_git,
                workspace=self.settings.workspace,
                clone_timeout=self.settings.clone_timeout,
            ) as source:
                report = self.analyzer_factory().analyze(source.path)
            report.root = project.source  # not a temporary checkout path
            self.repo.save_result(analysis_id, report, revision=source.revision)
            log.info("analysis %s of %s completed", analysis_id, project.name)
        except SourceError as exc:
            self.repo.mark_failed(analysis_id, str(exc))
        except Exception as exc:  # keep the worker alive; the record explains what happened
            log.exception("analysis %s failed", analysis_id)
            self.repo.mark_failed(analysis_id, f"{type(exc).__name__}: {exc}")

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
