from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from codelens.analyzer import ProjectAnalyzer
from codelens.models import ProjectReport
from codelens.storage import (
    AnalysisStatus,
    DuplicateProjectError,
    FileQuery,
    FunctionQuery,
    NotFoundError,
)
from codelens.storage.sql import SqlRepository

MakeProject = Callable[[dict[str, str]], Path]


@pytest.fixture
def repo(db_url: str) -> Iterator[SqlRepository]:
    repository = SqlRepository.from_url(db_url)
    yield repository
    repository.close()


@pytest.fixture
def report(make_project: MakeProject) -> ProjectReport:
    root = make_project(
        {
            "pkg/core.py": "def simple():\n    return 1\n\n"
            "def branchy(x):\n"
            + "".join(f"    if x == {i}:\n        return {i}\n" for i in range(6)),
            "pkg/api.py": (
                "from pkg import core\n\nclass Api:\n"
                "    def get(self, a, b):\n        return a or b\n"
            ),
            "web/app.js": "export function run(a) { return a ? 1 : 2; }\n",
        }
    )
    return ProjectAnalyzer().analyze(root)


def test_project_crud(repo: SqlRepository) -> None:
    project = repo.create_project("demo", "/tmp/demo", "path")
    assert repo.get_project(project.id) == project
    assert project.created_at.tzinfo is not None
    with pytest.raises(DuplicateProjectError):
        repo.create_project("demo", "/elsewhere", "path")
    assert repo.list_projects().total == 1
    assert repo.delete_project(project.id)
    assert not repo.delete_project(project.id)
    assert repo.get_project(project.id) is None


def test_analysis_lifecycle(repo: SqlRepository, report: ProjectReport) -> None:
    project = repo.create_project("demo", "/tmp/demo", "path")
    analysis = repo.create_analysis(project.id)
    assert analysis.status is AnalysisStatus.PENDING

    assert repo.claim(analysis.id, "worker-1", lease_seconds=60)
    assert not repo.claim(analysis.id, "worker-2", lease_seconds=60)  # already taken
    assert repo.get_analysis(analysis.id).status is AnalysisStatus.RUNNING  # type: ignore[union-attr]

    done = repo.save_result(analysis.id, report, revision="abc123")
    assert done.status is AnalysisStatus.COMPLETED
    assert done.revision == "abc123"
    assert done.summary is not None and done.summary["files"] == 3
    assert done.duration_seconds is not None and done.duration_seconds >= 0

    restored = repo.get_report(analysis.id)
    assert restored is not None and restored.to_dict() == report.to_dict()


def test_failures_and_restart_recovery(repo: SqlRepository) -> None:
    project = repo.create_project("demo", "/tmp/demo", "path")
    failed = repo.create_analysis(project.id)
    repo.mark_failed(failed.id, "boom")
    assert repo.get_analysis(failed.id).error == "boom"  # type: ignore[union-attr]

    stuck = [repo.create_analysis(project.id) for _ in range(2)]
    assert repo.claim(stuck[0].id, "worker-1", lease_seconds=60)
    assert repo.fail_unfinished("restarted") == 2
    assert all(repo.get_analysis(a.id).status is AnalysisStatus.FAILED for a in stuck)  # type: ignore[union-attr]


def test_unknown_ids_raise(repo: SqlRepository) -> None:
    with pytest.raises(NotFoundError):
        repo.create_analysis(999)
    assert not repo.claim(999, "worker-1", lease_seconds=60)
    with pytest.raises(NotFoundError):
        repo.mark_failed(999, "nope")
    assert repo.get_analysis(999) is None
    assert repo.get_report(999) is None


def test_function_and_file_queries(repo: SqlRepository, report: ProjectReport) -> None:
    project = repo.create_project("demo", "/tmp/demo", "path")
    analysis_id = repo.create_analysis(project.id).id
    repo.save_result(analysis_id, report)

    page = repo.query_functions(analysis_id, FunctionQuery(min_complexity=2))
    assert [(f.qualified_name, f.complexity) for f in page.items] == [
        ("branchy", 7),
        ("Api.get", 2),
        ("run", 2),
    ]
    assert page.total == 3

    py_only = repo.query_functions(analysis_id, FunctionQuery(language="python", order_by="path"))
    assert [f.qualified_name for f in py_only.items] == ["Api.get", "simple", "branchy"]

    paged = repo.query_functions(analysis_id, FunctionQuery(limit=1, offset=1))
    assert paged.total == 4 and len(paged.items) == 1

    files = repo.query_files(analysis_id, FileQuery(order_by="imported_by"))
    assert files.items[0].path == "pkg/core.py" and files.items[0].imported_by == 1
    under_pkg = repo.query_files(analysis_id, FileQuery(path_prefix="pkg/"))
    assert {f.path for f in under_pkg.items} == {"pkg/core.py", "pkg/api.py"}


def test_path_prefix_is_not_a_wildcard(repo: SqlRepository, report: ProjectReport) -> None:
    project = repo.create_project("demo", "/tmp/demo", "path")
    analysis_id = repo.create_analysis(project.id).id
    repo.save_result(analysis_id, report)
    assert repo.query_files(analysis_id, FileQuery(path_prefix="%")).total == 0


def test_deleting_a_project_removes_its_analyses(
    repo: SqlRepository, report: ProjectReport
) -> None:
    project = repo.create_project("demo", "/tmp/demo", "path")
    analysis_id = repo.create_analysis(project.id).id
    repo.save_result(analysis_id, report)
    repo.delete_project(project.id)
    assert repo.get_analysis(analysis_id) is None
    assert repo.query_functions(analysis_id, FunctionQuery()).total == 0
