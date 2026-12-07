from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from codelens.cli import EXIT_OK, EXIT_THRESHOLD_EXCEEDED, EXIT_USAGE, main

MakeProject = Callable[[dict[str, str]], Path]

BRANCHY = "def branchy(x):\n" + "".join(
    f"    if x == {i}:\n        return {i}\n" for i in range(12)
)


@pytest.fixture
def project(make_project: MakeProject) -> Path:
    return make_project({"pkg/core.py": BRANCHY, "pkg/util.py": "from pkg import core\n"})


def test_text_report(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["analyze", str(project)]) == EXIT_OK
    out = capsys.readouterr().out
    assert "Files analyzed:   2" in out
    assert "branchy" in out
    assert "No circular dependencies." in out


def test_json_report_is_valid(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["analyze", str(project), "--format", "json"]) == EXIT_OK
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["files"] == 2
    assert data["dependencies"]["edges"]["pkg/util.py"] == ["pkg/core.py"]


def test_markdown_report_to_file(project: Path, tmp_path: Path) -> None:
    out_file = tmp_path / "report.md"
    assert main(["analyze", str(project), "-f", "markdown", "-o", str(out_file), "-q"]) == EXIT_OK
    content = out_file.read_text(encoding="utf-8")
    assert content.startswith("# CodeLens report")
    assert "`branchy`" in content


def test_fail_over_sets_exit_code_for_ci(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["analyze", str(project), "--fail-over", "20"]) == EXIT_OK
    assert main(["analyze", str(project), "--fail-over", "10"]) == EXIT_THRESHOLD_EXCEEDED
    assert "exceed complexity 10" in capsys.readouterr().err


def test_bad_path(tmp_path: Path) -> None:
    assert main(["analyze", str(tmp_path / "missing")]) == EXIT_USAGE


def test_languages_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["languages"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "python" in out and "java" in out and "javascript" in out
