from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from codelens.api.app import create_app
from codelens.api.settings import Settings
from codelens.storage.sql import SqlRepository

MakeProject = Callable[[dict[str, str]], Path]

BRANCHY = "def branchy(x):\n" + "".join(
    f"    if x == {i}:\n        return {i}\n" for i in range(11)
)


@pytest.fixture
def project_dir(make_project: MakeProject) -> Path:
    return (
        make_project(
            {
                "proj/pkg/core.py": BRANCHY,
                "proj/pkg/util.py": "from pkg import core\n\ndef helper(a):\n    return a\n",
                "proj/web/app.js": "import React from 'react';\nexport const f = (a) => a && 1;\n",
            }
        )
        / "proj"
    )


@pytest.fixture
def client(project_dir: Path, db_url: str) -> Iterator[TestClient]:
    settings = Settings(database_url=db_url, allowed_roots=(project_dir.parent.resolve(),))
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def create_and_analyze(client: TestClient, source: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    project = client.post("/projects", json={"source": str(source)}).json()
    started = client.post(f"/projects/{project['id']}/analyses")
    assert started.status_code == 202
    assert started.json()["status"] == "pending"
    # TestClient runs background tasks before returning, so the analysis is done
    analysis = client.get(f"/analyses/{started.json()['id']}").json()
    return project, analysis


def test_health(client: TestClient) -> None:
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert "python" in body["languages"]


def test_full_flow(client: TestClient, project_dir: Path) -> None:
    project, analysis = create_and_analyze(client, project_dir)
    assert project["name"] == "proj" and project["source_type"] == "path"
    assert analysis["status"] == "completed", analysis["error"]
    assert analysis["summary"]["files"] == 3
    assert analysis["duration_seconds"] is not None

    fns = client.get(f"/analyses/{analysis['id']}/functions", params={"min_complexity": 5}).json()
    assert fns["total"] == 1
    assert fns["items"][0]["qualified_name"] == "branchy"
    assert fns["items"][0]["rank"] == "C"

    files = client.get(
        f"/analyses/{analysis['id']}/files", params={"language": "javascript"}
    ).json()
    assert [f["path"] for f in files["items"]] == ["web/app.js"]

    deps = client.get(f"/analyses/{analysis['id']}/dependencies").json()
    assert deps["edges"]["pkg/util.py"] == ["pkg/core.py"]

    report = client.get(f"/analyses/{analysis['id']}/report").json()
    assert report["summary"]["functions"] == 3
    assert report["root"] == project["source"]

    markdown = client.get(f"/analyses/{analysis['id']}/report", params={"format": "markdown"})
    assert markdown.headers["content-type"].startswith("text/markdown")
    assert markdown.text.startswith("# CodeLens report")

    history = client.get(f"/projects/{project['id']}/analyses").json()
    assert history["total"] == 1


def test_trend_and_compare(client: TestClient, project_dir: Path) -> None:
    project, first = create_and_analyze(client, project_dir)
    (project_dir / "pkg" / "extra.py").write_text(
        BRANCHY.replace("branchy", "worse"), encoding="utf-8"
    )
    second = client.post(f"/projects/{project['id']}/analyses").json()

    trend = client.get(f"/projects/{project['id']}/trend").json()
    assert [p["analysis_id"] for p in trend] == [first["id"], second["id"]]
    assert [p["files"] for p in trend] == [3, 4]

    diff = client.get(f"/analyses/{second['id']}/compare", params={"base": first["id"]}).json()
    assert diff["added_files"] == ["pkg/extra.py"]
    assert [f["qualified_name"] for f in diff["new_complex_functions"]] == ["worse"]
    assert diff["has_regressions"] is True


def test_errors_map_to_status_codes(client: TestClient, project_dir: Path, tmp_path: Path) -> None:
    assert client.get("/projects/999").status_code == 404
    assert client.get("/analyses/999").status_code == 404
    assert client.post("/projects/999/analyses").status_code == 404
    assert client.delete("/projects/999").status_code == 404

    outside = tmp_path.parent
    rejected = client.post("/projects", json={"source": str(outside)})
    assert rejected.status_code == 422
    assert "allowed roots" in rejected.json()["detail"]

    assert (
        client.post("/projects", json={"source": "https://user:pw@github.com/a/b"}).status_code
        == 422
    )

    client.post("/projects", json={"source": str(project_dir), "name": "dup"})
    duplicate = client.post("/projects", json={"source": str(project_dir), "name": "dup"})
    assert duplicate.status_code == 409


def test_report_of_unfinished_analysis_is_a_conflict(project_dir: Path, db_url: str) -> None:
    settings = Settings(database_url=db_url, allowed_roots=(project_dir.parent.resolve(),))
    repo = SqlRepository.from_url(db_url)
    project = repo.create_project("p", str(project_dir), "path")
    pending = repo.create_analysis(project.id)
    app = create_app(settings, repository=repo)
    # No `with`: the startup hook (which fails unfinished analyses) does not run.
    client = TestClient(app)
    response = client.get(f"/analyses/{pending.id}/report")
    assert response.status_code == 409
    assert "pending" in response.json()["detail"]
    repo.close()


def test_failed_analysis_records_the_error(client: TestClient, project_dir: Path) -> None:
    project = client.post("/projects", json={"source": str(project_dir)}).json()
    for child in sorted(project_dir.rglob("*"), reverse=True):
        child.unlink() if child.is_file() else child.rmdir()
    project_dir.rmdir()
    started = client.post(f"/projects/{project['id']}/analyses").json()
    analysis = client.get(f"/analyses/{started['id']}").json()
    assert analysis["status"] == "failed"
    assert "not a directory" in analysis["error"]


def test_delete_project(client: TestClient, project_dir: Path) -> None:
    project, analysis = create_and_analyze(client, project_dir)
    assert client.delete(f"/projects/{project['id']}").status_code == 204
    assert client.get(f"/analyses/{analysis['id']}").status_code == 404


def test_snippet_analysis(client: TestClient) -> None:
    body = client.post(
        "/snippets/analyze", json={"filename": "x.py", "source": "def f(a):\n    return a or 1\n"}
    ).json()
    assert body["functions"][0]["complexity"] == 2
    unsupported = client.post("/snippets/analyze", json={"filename": "x.rb", "source": "puts 1"})
    assert unsupported.status_code == 422


def test_pagination_validation(client: TestClient) -> None:
    assert client.get("/projects", params={"limit": 0}).status_code == 422
    assert client.get("/projects", params={"limit": 501}).status_code == 422


def test_restart_marks_interrupted_analyses_failed(project_dir: Path, db_url: str) -> None:
    repo = SqlRepository.from_url(db_url)
    project = repo.create_project("p", str(project_dir), "path")
    stuck = repo.create_analysis(project.id)
    assert repo.claim(stuck.id, "inline-old-process", lease_seconds=60)
    with TestClient(create_app(Settings(database_url=db_url), repository=repo)) as client:
        body = client.get(f"/analyses/{stuck.id}").json()
    assert body["status"] == "failed"
    assert "restarted" in body["error"]
    repo.close()
