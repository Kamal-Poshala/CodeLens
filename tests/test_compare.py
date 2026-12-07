from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from codelens.analyzer import ProjectAnalyzer
from codelens.cli import EXIT_OK, EXIT_THRESHOLD_EXCEEDED, main
from codelens.compare import compare_reports, render_comparison
from codelens.models import ProjectReport

MakeProject = Callable[[dict[str, str]], Path]


def branches(name: str, n: int) -> str:
    body = "".join(f"    if x == {i}:\n        return {i}\n" for i in range(n))
    return f"def {name}(x):\n{body}    return -1\n"


@pytest.fixture
def before_after(tmp_path: Path) -> tuple[ProjectReport, ProjectReport]:
    def build(folder: str, files: dict[str, str]) -> ProjectReport:
        root = tmp_path / folder
        for rel, src in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(src, encoding="utf-8")
        return ProjectAnalyzer().analyze(root)

    base = build(
        "v1",
        {
            "app/a.py": branches("grows", 2) + branches("shrinks", 8),
            "app/old.py": "import requests\n",
            "app/b.py": "",
        },
    )
    head = build(
        "v2",
        {
            "app/a.py": branches("grows", 9) + branches("shrinks", 1) + branches("brand_new", 15),
            "app/b.py": "from app import c\n",
            "app/c.py": "from app import b\nimport httpx\n",
        },
    )
    return base, head


def test_comparison_finds_function_changes(
    before_after: tuple[ProjectReport, ProjectReport],
) -> None:
    result = compare_reports(*before_after)
    assert [(c.qualified_name, c.before, c.after) for c in result.worsened_functions] == [
        ("grows", 3, 10)
    ]
    assert [(c.qualified_name, c.before, c.after) for c in result.improved_functions] == [
        ("shrinks", 9, 2)
    ]
    assert [(c.qualified_name, c.after) for c in result.new_complex_functions] == [
        ("brand_new", 16)
    ]


def test_comparison_finds_structural_changes(
    before_after: tuple[ProjectReport, ProjectReport],
) -> None:
    result = compare_reports(*before_after)
    assert result.added_files == ["app/c.py"]
    assert result.removed_files == ["app/old.py"]
    assert result.new_cycles == [["app/b.py", "app/c.py"]]
    assert result.resolved_cycles == []
    assert result.added_dependencies == ["python:httpx"]
    assert result.removed_dependencies == ["python:requests"]
    assert result.has_regressions
    metrics = {m.name: m for m in result.metrics}
    assert metrics["files"].change == 0
    assert metrics["circular_dependencies"].after == 1


def test_identical_reports_have_no_regressions(
    before_after: tuple[ProjectReport, ProjectReport],
) -> None:
    base, _ = before_after
    result = compare_reports(base, base)
    assert not result.has_regressions
    assert not result.worsened_functions and not result.added_files
    assert "No regressions." in render_comparison(result)


def test_compare_cli(
    before_after: tuple[ProjectReport, ProjectReport],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base, head = before_after
    base_file, head_file = tmp_path / "base.json", tmp_path / "head.json"
    base_file.write_text(json.dumps(base.to_dict()), encoding="utf-8")
    head_file.write_text(json.dumps(head.to_dict()), encoding="utf-8")

    assert main(["compare", str(base_file), str(head_file)]) == EXIT_OK
    text = capsys.readouterr().out
    assert "New complex functions (1):" in text and "brand_new" in text
    assert "Regressions found." in text

    assert main(["compare", str(base_file), str(head_file), "--fail-on-regression"]) == (
        EXIT_THRESHOLD_EXCEEDED
    )
    capsys.readouterr()
    assert main(["compare", str(base_file), str(head_file), "-f", "json"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["has_regressions"] is True
