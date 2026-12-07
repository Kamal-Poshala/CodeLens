"""Request and response models: the API's public contract (shown in /docs)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class _FromAttributes(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ProjectCreate(BaseModel):
    source: str = Field(
        description="A public https git URL, or a folder under the server's allowed roots",
        examples=["https://github.com/pallets/flask"],
        min_length=1,
        max_length=2000,
    )
    name: str | None = Field(
        default=None, max_length=200, description="Defaults to the repo or folder name"
    )


class ProjectOut(_FromAttributes):
    id: int
    name: str
    source: str
    source_type: Literal["path", "git"]
    created_at: datetime


class AnalysisOut(_FromAttributes):
    id: int
    project_id: int
    status: Literal["pending", "running", "completed", "failed"]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    duration_seconds: float | None
    error: str | None
    revision: str | None = Field(description="Commit SHA analyzed, for git sources")
    summary: dict[str, Any] | None
    attempts: int = Field(description="Times a worker claimed it (more than 1 = retried)")
    worker_id: str | None = Field(description="Worker that ran (or is running) it")


class PageOut(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int


class FunctionOut(_FromAttributes):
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


class FileOut(_FromAttributes):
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


class TrendPoint(BaseModel):
    analysis_id: int
    finished_at: datetime | None
    revision: str | None
    files: int
    code_lines: int
    functions: int
    average_complexity: float
    documentation_coverage: float
    circular_dependencies: int


class SnippetIn(BaseModel):
    filename: str = Field(
        description="Used to pick the language, e.g. app.py", examples=["app.py"], max_length=500
    )
    source: str


class HealthOut(BaseModel):
    status: Literal["ok"]
    version: str
    languages: list[str]
