"""Storage interface: what the service layer needs from a database.

The API depends only on ``Repository``. ``SqlRepository`` implements it with
SQLAlchemy (SQLite by default, PostgreSQL by changing the URL); a test or a
different backend can provide another implementation.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Literal

from codelens.models import ProjectReport


class AnalysisStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


SourceType = Literal["path", "git"]


class StorageError(Exception):
    pass


class DuplicateProjectError(StorageError):
    pass


class NotFoundError(StorageError):
    pass


class LeaseLostError(StorageError):
    """The worker no longer owns the analysis (its lease expired and it was reclaimed)."""


@dataclass
class Project:
    id: int
    name: str
    source: str
    source_type: SourceType
    created_at: datetime


@dataclass
class AnalysisRecord:
    id: int
    project_id: int
    status: AnalysisStatus
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    revision: str | None = None  # git commit of the analyzed tree, when known
    summary: dict[str, Any] | None = None  # headline numbers once completed
    attempts: int = 0  # how many times a worker has claimed it
    worker_id: str | None = None  # the worker that holds (or last held) it

    @property
    def duration_seconds(self) -> float | None:
        if self.started_at and self.finished_at:
            return round((self.finished_at - self.started_at).total_seconds(), 3)
        return None


@dataclass
class FunctionRow:
    path: str
    language: str
    qualified_name: str
    start_line: int
    end_line: int
    complexity: int
    rank: str
    parameters: int
    length: int
    is_method: bool
    has_docstring: bool


@dataclass
class FileRow:
    path: str
    language: str
    total_lines: int
    code_lines: int
    comment_lines: int
    functions: int
    classes: int
    max_complexity: int
    imported_by: int
    imports: int
    has_syntax_errors: bool


@dataclass
class Page:
    items: list[Any]
    total: int
    limit: int
    offset: int


@dataclass
class FunctionQuery:
    min_complexity: int = 0
    language: str | None = None
    path_prefix: str | None = None
    order_by: Literal["complexity", "length", "parameters", "path"] = "complexity"
    limit: int = 50
    offset: int = 0


@dataclass
class FileQuery:
    language: str | None = None
    path_prefix: str | None = None
    order_by: Literal["code_lines", "max_complexity", "imported_by", "path"] = "code_lines"
    limit: int = 50
    offset: int = 0


class Repository(ABC):
    def close(self) -> None:  # noqa: B027 - optional hook, not abstract
        """Release connections. Safe to call more than once."""

    def ping(self) -> bool:
        """True if the backing store is reachable (used by readiness checks)."""
        return True

    def schema_is_current(self) -> bool:
        """True if no migrations are pending."""
        return True

    # ---- projects ---------------------------------------------------------
    @abstractmethod
    def create_project(self, name: str, source: str, source_type: SourceType) -> Project: ...

    @abstractmethod
    def get_project(self, project_id: int) -> Project | None: ...

    @abstractmethod
    def list_projects(self, limit: int = 50, offset: int = 0) -> Page: ...

    @abstractmethod
    def delete_project(self, project_id: int) -> bool: ...

    # ---- analysis lifecycle ---------------------------------------------
    @abstractmethod
    def create_analysis(self, project_id: int) -> AnalysisRecord: ...

    # A worker *claims* an analysis before working on it. The claim is atomic
    # (two workers can never both win) and carries a lease: if the worker dies,
    # the lease expires and another worker may reclaim the analysis, up to
    # ``max_attempts`` claims in total.
    @abstractmethod
    def claim(self, analysis_id: int, worker_id: str, lease_seconds: float) -> bool:
        """Claim one specific pending analysis. False if it is not claimable."""

    @abstractmethod
    def claim_next(
        self, worker_id: str, lease_seconds: float, max_attempts: int
    ) -> AnalysisRecord | None:
        """Claim the oldest pending analysis, or one whose lease expired."""

    @abstractmethod
    def renew_lease(self, analysis_id: int, worker_id: str, lease_seconds: float) -> bool:
        """Extend the lease while working. False if the worker lost the analysis."""

    @abstractmethod
    def save_result(
        self,
        analysis_id: int,
        report: ProjectReport,
        revision: str | None = None,
        worker_id: str | None = None,
    ) -> AnalysisRecord:
        """Store a completed report. With ``worker_id``, raises LeaseLostError if not owner."""

    @abstractmethod
    def mark_failed(self, analysis_id: int, error: str, worker_id: str | None = None) -> None: ...

    @abstractmethod
    def fail_unfinished(self, reason: str) -> int:
        """Mark pending/running analyses as failed (e.g. after a restart). Returns the count."""

    # ---- reads -----------------------------------------------------------
    @abstractmethod
    def get_analysis(self, analysis_id: int) -> AnalysisRecord | None: ...

    @abstractmethod
    def list_analyses(self, project_id: int, limit: int = 50, offset: int = 0) -> Page: ...

    @abstractmethod
    def get_report(self, analysis_id: int) -> ProjectReport | None: ...

    @abstractmethod
    def query_functions(self, analysis_id: int, query: FunctionQuery) -> Page: ...

    @abstractmethod
    def query_files(self, analysis_id: int, query: FileQuery) -> Page: ...
