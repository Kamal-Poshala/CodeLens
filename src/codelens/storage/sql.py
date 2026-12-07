"""SQLAlchemy implementation of the Repository.

Each analysis is stored twice, on purpose:

* the full ``ProjectReport`` as JSON, so any report can be rebuilt exactly;
* one row per file and per function, so questions like "functions over
  complexity 20 under src/api" are answered by an indexed SQL query instead of
  loading and filtering a large JSON document.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    and_,
    create_engine,
    event,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    sessionmaker,
)
from sqlalchemy.pool import StaticPool

from codelens.models import ProjectReport
from codelens.storage.repository import (
    AnalysisRecord,
    AnalysisStatus,
    DuplicateProjectError,
    FileQuery,
    FileRow,
    FunctionQuery,
    FunctionRow,
    LeaseLostError,
    NotFoundError,
    Page,
    Project,
    Repository,
    SourceType,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    # SQLite does not keep time zones; everything is stored as UTC.
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


class Base(DeclarativeBase):
    pass


class ProjectRow(Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    source: Mapped[str] = mapped_column(String(2000))
    source_type: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    analyses: Mapped[list[AnalysisRow]] = relationship(
        back_populates="project", cascade="all, delete-orphan", passive_deletes=True
    )


class AnalysisRow(Base):
    __tablename__ = "analyses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(
        String(20), default=AnalysisStatus.PENDING.value, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    revision: Mapped[str | None] = mapped_column(String(64))

    # job queue bookkeeping (migration 0002)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    worker_id: Mapped[str | None] = mapped_column(String(200))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # headline numbers, denormalized for cheap history/trend queries
    files: Mapped[int | None] = mapped_column(Integer)
    code_lines: Mapped[int | None] = mapped_column(Integer)
    functions: Mapped[int | None] = mapped_column(Integer)
    classes: Mapped[int | None] = mapped_column(Integer)
    average_complexity: Mapped[float | None] = mapped_column(Float)
    documentation_coverage: Mapped[float | None] = mapped_column(Float)
    circular_dependencies: Mapped[int | None] = mapped_column(Integer)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    report: Mapped[dict[str, Any] | None] = mapped_column(JSON, deferred=True)

    project: Mapped[ProjectRow] = relationship(back_populates="analyses")


class FileMetricRow(Base):
    __tablename__ = "file_metrics"
    __table_args__ = (Index("ix_file_metrics_analysis_path", "analysis_id", "path"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    analysis_id: Mapped[int] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"))
    path: Mapped[str] = mapped_column(String(1000))
    language: Mapped[str] = mapped_column(String(40))
    total_lines: Mapped[int] = mapped_column(Integer)
    code_lines: Mapped[int] = mapped_column(Integer)
    comment_lines: Mapped[int] = mapped_column(Integer)
    functions: Mapped[int] = mapped_column(Integer)
    classes: Mapped[int] = mapped_column(Integer)
    max_complexity: Mapped[int] = mapped_column(Integer)
    imported_by: Mapped[int] = mapped_column(Integer)
    imports: Mapped[int] = mapped_column(Integer)
    has_syntax_errors: Mapped[bool] = mapped_column(Boolean)


class FunctionMetricRow(Base):
    __tablename__ = "function_metrics"
    __table_args__ = (
        Index("ix_function_metrics_analysis_complexity", "analysis_id", "complexity"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    analysis_id: Mapped[int] = mapped_column(ForeignKey("analyses.id", ondelete="CASCADE"))
    path: Mapped[str] = mapped_column(String(1000))
    language: Mapped[str] = mapped_column(String(40))
    qualified_name: Mapped[str] = mapped_column(String(1000))
    start_line: Mapped[int] = mapped_column(Integer)
    end_line: Mapped[int] = mapped_column(Integer)
    complexity: Mapped[int] = mapped_column(Integer)
    rank: Mapped[str] = mapped_column(String(1))
    parameters: Mapped[int] = mapped_column(Integer)
    length: Mapped[int] = mapped_column(Integer)
    is_method: Mapped[bool] = mapped_column(Boolean)
    has_docstring: Mapped[bool] = mapped_column(Boolean)


# ---------------------------------------------------------------------------
def create_db_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        in_memory = url in ("sqlite://", "sqlite:///:memory:")
        engine = create_engine(
            url,
            connect_args={"check_same_thread": False},
            # one shared connection, or every session would see an empty database
            poolclass=StaticPool if in_memory else None,
        )

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection: Any, _record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")  # needed for ON DELETE CASCADE
            if not in_memory:
                cursor.execute("PRAGMA journal_mode=WAL")  # readers don't block the writer
            cursor.close()

        return engine
    return create_engine(url, pool_pre_ping=True)


class SqlRepository(Repository):
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._sessions = sessionmaker(engine, expire_on_commit=False)

    @classmethod
    def from_url(cls, url: str, migrate: bool = True) -> SqlRepository:
        """Connect, and by default bring the schema up to date with Alembic."""
        repo = cls(create_db_engine(url))
        if migrate:
            repo.migrate()
        return repo

    def migrate(self) -> None:
        from codelens.storage.migrate import upgrade

        upgrade(self.engine)

    def close(self) -> None:
        self.engine.dispose()

    def schema_is_current(self) -> bool:
        from codelens.storage.migrate import is_up_to_date

        return is_up_to_date(self.engine)

    def ping(self) -> bool:
        try:
            with self.engine.connect() as connection:
                connection.execute(select(1))
            return True
        except Exception:
            return False

    @contextmanager
    def _session(self) -> Iterator[Session]:
        with self._sessions() as session, session.begin():
            yield session

    # ---- conversions ------------------------------------------------------
    @staticmethod
    def _project(row: ProjectRow) -> Project:
        return Project(
            id=row.id,
            name=row.name,
            source=row.source,
            source_type=row.source_type,  # type: ignore[arg-type]
            created_at=_aware(row.created_at),  # type: ignore[arg-type]
        )

    @staticmethod
    def _analysis(row: AnalysisRow) -> AnalysisRecord:
        return AnalysisRecord(
            id=row.id,
            project_id=row.project_id,
            status=AnalysisStatus(row.status),
            created_at=_aware(row.created_at),  # type: ignore[arg-type]
            started_at=_aware(row.started_at),
            finished_at=_aware(row.finished_at),
            error=row.error,
            revision=row.revision,
            summary=row.summary,
            attempts=row.attempts or 0,
            worker_id=row.worker_id,
        )

    def _get_analysis_row(self, session: Session, analysis_id: int) -> AnalysisRow:
        row = session.get(AnalysisRow, analysis_id)
        if row is None:
            raise NotFoundError(f"analysis {analysis_id} not found")
        return row

    # ---- projects ---------------------------------------------------------
    def create_project(self, name: str, source: str, source_type: SourceType) -> Project:
        try:
            with self._session() as s:
                row = ProjectRow(name=name, source=source, source_type=source_type)
                s.add(row)
                s.flush()
                return self._project(row)
        except IntegrityError as exc:
            raise DuplicateProjectError(f"a project named {name!r} already exists") from exc

    def get_project(self, project_id: int) -> Project | None:
        with self._session() as s:
            row = s.get(ProjectRow, project_id)
            return self._project(row) if row else None

    def list_projects(self, limit: int = 50, offset: int = 0) -> Page:
        with self._session() as s:
            total = s.scalar(select(func.count(ProjectRow.id))) or 0
            rows = s.scalars(
                select(ProjectRow).order_by(ProjectRow.id).limit(limit).offset(offset)
            ).all()
            return Page([self._project(r) for r in rows], total, limit, offset)

    def delete_project(self, project_id: int) -> bool:
        with self._session() as s:
            row = s.get(ProjectRow, project_id)
            if row is None:
                return False
            s.delete(row)
            return True

    # ---- analysis lifecycle ---------------------------------------------
    def create_analysis(self, project_id: int) -> AnalysisRecord:
        with self._session() as s:
            if s.get(ProjectRow, project_id) is None:
                raise NotFoundError(f"project {project_id} not found")
            row = AnalysisRow(project_id=project_id, status=AnalysisStatus.PENDING.value)
            s.add(row)
            s.flush()
            return self._analysis(row)

    # ---- job queue ------------------------------------------------------
    def _try_claim(
        self, s: Session, row_id: int, seen_status: str, worker_id: str, lease_seconds: float
    ) -> bool:
        """Compare-and-set: succeeds only if nobody changed the row since we looked.

        A single conditional UPDATE is atomic on every database, so two workers
        racing for the same analysis cannot both see ``rowcount == 1``.
        """
        now = _utcnow()
        conditions = [AnalysisRow.id == row_id, AnalysisRow.status == seen_status]
        if seen_status == AnalysisStatus.RUNNING.value:
            conditions.append(AnalysisRow.lease_expires_at < now)
        result = s.execute(
            update(AnalysisRow)
            .where(*conditions)
            .values(
                status=AnalysisStatus.RUNNING.value,
                worker_id=worker_id,
                attempts=AnalysisRow.attempts + 1,
                started_at=now,
                lease_expires_at=now + timedelta(seconds=lease_seconds),
                error=None,
            )
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1  # type: ignore[attr-defined, no-any-return]

    def claim(self, analysis_id: int, worker_id: str, lease_seconds: float) -> bool:
        with self._session() as s:
            return self._try_claim(
                s, analysis_id, AnalysisStatus.PENDING.value, worker_id, lease_seconds
            )

    def claim_next(
        self, worker_id: str, lease_seconds: float, max_attempts: int
    ) -> AnalysisRecord | None:
        now = _utcnow()
        claimable = or_(
            AnalysisRow.status == AnalysisStatus.PENDING.value,
            and_(
                AnalysisRow.status == AnalysisStatus.RUNNING.value,
                AnalysisRow.lease_expires_at < now,
            ),
        )
        try:
            return self._claim_next(claimable, now, worker_id, lease_seconds, max_attempts)
        except OperationalError as exc:
            # SQLite allows one writer: a worker that lost the race sees
            # "database is locked". Nothing was claimed; it will poll again.
            if "locked" in str(exc).lower():
                return None
            raise

    def _claim_next(
        self,
        claimable: Any,
        now: datetime,
        worker_id: str,
        lease_seconds: float,
        max_attempts: int,
    ) -> AnalysisRecord | None:
        with self._session() as s:
            candidates = s.execute(
                select(AnalysisRow.id, AnalysisRow.status, AnalysisRow.attempts)
                .where(claimable)
                .order_by(AnalysisRow.id)
                .limit(10)
            ).all()
            for row_id, status, attempts in candidates:
                if status == AnalysisStatus.RUNNING.value and attempts >= max_attempts:
                    # its worker died `max_attempts` times: stop retrying
                    s.execute(
                        update(AnalysisRow)
                        .where(AnalysisRow.id == row_id, AnalysisRow.status == status)
                        .values(
                            status=AnalysisStatus.FAILED.value,
                            finished_at=now,
                            lease_expires_at=None,
                            error=f"gave up after {attempts} attempts: the worker stopped "
                            "responding (crashed, killed or ran out of memory)",
                        )
                    )
                    continue
                if self._try_claim(s, row_id, status, worker_id, lease_seconds):
                    return self._analysis(self._get_analysis_row(s, row_id))
        return None

    def renew_lease(self, analysis_id: int, worker_id: str, lease_seconds: float) -> bool:
        with self._session() as s:
            result = s.execute(
                update(AnalysisRow)
                .where(
                    AnalysisRow.id == analysis_id,
                    AnalysisRow.worker_id == worker_id,
                    AnalysisRow.status == AnalysisStatus.RUNNING.value,
                )
                .values(lease_expires_at=_utcnow() + timedelta(seconds=lease_seconds))
            )
            return result.rowcount == 1  # type: ignore[attr-defined, no-any-return]

    def _owned_row(self, s: Session, analysis_id: int, worker_id: str | None) -> AnalysisRow:
        row = self._get_analysis_row(s, analysis_id)
        if worker_id is not None and (
            row.worker_id != worker_id or row.status != AnalysisStatus.RUNNING.value
        ):
            raise LeaseLostError(f"analysis {analysis_id} is no longer owned by worker {worker_id}")
        return row

    def mark_failed(self, analysis_id: int, error: str, worker_id: str | None = None) -> None:
        with self._session() as s:
            row = self._owned_row(s, analysis_id, worker_id)
            row.status = AnalysisStatus.FAILED.value
            row.error = error[:4000]
            row.finished_at = _utcnow()
            row.lease_expires_at = None

    def fail_unfinished(self, reason: str) -> int:
        unfinished = (AnalysisStatus.PENDING.value, AnalysisStatus.RUNNING.value)
        with self._session() as s:
            rows = s.scalars(select(AnalysisRow).where(AnalysisRow.status.in_(unfinished))).all()
            for row in rows:
                row.status = AnalysisStatus.FAILED.value
                row.error = reason
                row.finished_at = _utcnow()
            return len(rows)

    def save_result(
        self,
        analysis_id: int,
        report: ProjectReport,
        revision: str | None = None,
        worker_id: str | None = None,
    ) -> AnalysisRecord:
        summary = {**report.summary(), "circular_dependencies": len(report.dependencies.cycles)}
        fan_in = report.dependencies.fan_in()
        fan_out = report.dependencies.fan_out()
        with self._session() as s:
            row = self._owned_row(s, analysis_id, worker_id)
            row.status = AnalysisStatus.COMPLETED.value
            row.finished_at = _utcnow()
            row.lease_expires_at = None
            row.revision = revision
            row.files = summary["files"]
            row.code_lines = summary["lines"]["code"]
            row.functions = summary["functions"]
            row.classes = summary["classes"]
            row.average_complexity = summary["average_complexity"]
            row.documentation_coverage = summary["documentation_coverage"]
            row.circular_dependencies = len(report.dependencies.cycles)
            row.summary = summary
            row.report = report.to_dict()

            s.add_all(
                FileMetricRow(
                    analysis_id=analysis_id,
                    path=f.path,
                    language=f.language,
                    total_lines=f.lines.total,
                    code_lines=f.lines.code,
                    comment_lines=f.lines.comment,
                    functions=len(f.functions),
                    classes=len(f.classes),
                    max_complexity=max((fn.complexity for fn in f.functions), default=0),
                    imported_by=fan_in.get(f.path, 0),
                    imports=fan_out.get(f.path, 0),
                    has_syntax_errors=f.has_syntax_errors,
                )
                for f in report.files
            )
            s.add_all(
                FunctionMetricRow(
                    analysis_id=analysis_id,
                    path=f.path,
                    language=f.language,
                    qualified_name=fn.qualified_name,
                    start_line=fn.start_line,
                    end_line=fn.end_line,
                    complexity=fn.complexity,
                    rank=fn.rank,
                    parameters=fn.parameters,
                    length=fn.length,
                    is_method=fn.is_method,
                    has_docstring=fn.has_docstring,
                )
                for f, fn in report.all_functions
            )
            s.flush()
            return self._analysis(row)

    # ---- reads -----------------------------------------------------------
    def get_analysis(self, analysis_id: int) -> AnalysisRecord | None:
        with self._session() as s:
            row = s.get(AnalysisRow, analysis_id)
            return self._analysis(row) if row else None

    def list_analyses(self, project_id: int, limit: int = 50, offset: int = 0) -> Page:
        with self._session() as s:
            where = AnalysisRow.project_id == project_id
            total = s.scalar(select(func.count(AnalysisRow.id)).where(where)) or 0
            rows = s.scalars(
                select(AnalysisRow)
                .where(where)
                .order_by(AnalysisRow.id.desc())
                .limit(limit)
                .offset(offset)
            ).all()
            return Page([self._analysis(r) for r in rows], total, limit, offset)

    def get_report(self, analysis_id: int) -> ProjectReport | None:
        with self._session() as s:
            data = s.scalar(select(AnalysisRow.report).where(AnalysisRow.id == analysis_id))
            return ProjectReport.from_dict(data) if data else None

    def query_functions(self, analysis_id: int, query: FunctionQuery) -> Page:
        conditions = [
            FunctionMetricRow.analysis_id == analysis_id,
            FunctionMetricRow.complexity >= query.min_complexity,
        ]
        if query.language:
            conditions.append(FunctionMetricRow.language == query.language)
        if query.path_prefix:
            conditions.append(FunctionMetricRow.path.startswith(query.path_prefix, autoescape=True))
        order = {
            "complexity": (FunctionMetricRow.complexity.desc(), FunctionMetricRow.path),
            "length": (FunctionMetricRow.length.desc(), FunctionMetricRow.path),
            "parameters": (FunctionMetricRow.parameters.desc(), FunctionMetricRow.path),
            "path": (FunctionMetricRow.path, FunctionMetricRow.start_line),
        }[query.order_by]
        with self._session() as s:
            total = s.scalar(select(func.count(FunctionMetricRow.id)).where(*conditions)) or 0
            rows = s.scalars(
                select(FunctionMetricRow)
                .where(*conditions)
                .order_by(*order, FunctionMetricRow.start_line)
                .limit(query.limit)
                .offset(query.offset)
            ).all()
            items = [
                FunctionRow(
                    path=r.path,
                    language=r.language,
                    qualified_name=r.qualified_name,
                    start_line=r.start_line,
                    end_line=r.end_line,
                    complexity=r.complexity,
                    rank=r.rank,
                    parameters=r.parameters,
                    length=r.length,
                    is_method=r.is_method,
                    has_docstring=r.has_docstring,
                )
                for r in rows
            ]
            return Page(items, total, query.limit, query.offset)

    def query_files(self, analysis_id: int, query: FileQuery) -> Page:
        conditions = [FileMetricRow.analysis_id == analysis_id]
        if query.language:
            conditions.append(FileMetricRow.language == query.language)
        if query.path_prefix:
            conditions.append(FileMetricRow.path.startswith(query.path_prefix, autoescape=True))
        order = {
            "code_lines": FileMetricRow.code_lines.desc(),
            "max_complexity": FileMetricRow.max_complexity.desc(),
            "imported_by": FileMetricRow.imported_by.desc(),
            "path": FileMetricRow.path,
        }[query.order_by]
        with self._session() as s:
            total = s.scalar(select(func.count(FileMetricRow.id)).where(*conditions)) or 0
            rows = s.scalars(
                select(FileMetricRow)
                .where(*conditions)
                .order_by(order, FileMetricRow.path)
                .limit(query.limit)
                .offset(query.offset)
            ).all()
            items = [
                FileRow(
                    path=r.path,
                    language=r.language,
                    total_lines=r.total_lines,
                    code_lines=r.code_lines,
                    comment_lines=r.comment_lines,
                    functions=r.functions,
                    classes=r.classes,
                    max_complexity=r.max_complexity,
                    imported_by=r.imported_by,
                    imports=r.imports,
                    has_syntax_errors=r.has_syntax_errors,
                )
                for r in rows
            ]
            return Page(items, total, query.limit, query.offset)
