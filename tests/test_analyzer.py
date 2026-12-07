from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from codelens.analyzer import ProjectAnalyzer
from codelens.config import AnalysisConfig
from codelens.discovery import GitIgnore
from codelens.graph import find_cycles
from codelens.models import ProjectReport

MakeProject = Callable[[dict[str, str]], Path]

PY_PROJECT = {
    "src/shop/__init__.py": "",
    "src/shop/models.py": "from .pricing import price\nclass Order: pass\n",
    "src/shop/pricing.py": "from shop import models\nimport requests\ndef price(o): return 1\n",
    "src/shop/api.py": (
        "import os\nfrom shop.models import Order\nfrom . import pricing\n"
        "def handler(a, b, c, d, e, f):\n"
        + "".join(f"    if a == {i}:\n        return {i}\n" for i in range(12))
    ),
    "web/app.js": "import { h } from './lib/helpers';\nimport React from 'react';\n",
    "web/lib/helpers.js": "export function h() {}\n",
    "web/lib/index.js": "export * from './helpers.js';\n",
    "web/main.js": "const lib = require('./lib');\n",
    "java/com/acme/App.java": "package com.acme;\nimport com.acme.util.*;\npublic class App {}\n",
    "java/com/acme/util/Strings.java": "package com.acme.util;\npublic class Strings {}\n",
    "java/com/acme/util/Numbers.java": (
        "package com.acme.util;\nimport com.acme.App;\nimport java.util.List;\n"
        "public class Numbers {}\n"
    ),
    "README.md": "# not code",
    "node_modules/dep/index.js": "function ignored() {}",
    "build/generated.py": "def ignored(): pass",
}


@pytest.fixture
def report(make_project: MakeProject) -> ProjectReport:
    root = make_project(PY_PROJECT)
    return ProjectAnalyzer(AnalysisConfig(top_n=5)).analyze(root)


def test_discovers_only_source_files_outside_ignored_dirs(report: ProjectReport) -> None:
    paths = {f.path for f in report.files}
    assert "README.md" not in paths
    assert not any(p.startswith(("node_modules/", "build/")) for p in paths)
    assert len(paths) == 11


def test_python_dependencies_resolve_absolute_and_relative(report: ProjectReport) -> None:
    edges = report.dependencies.edges
    assert edges["src/shop/api.py"] == ["src/shop/models.py", "src/shop/pricing.py"]
    assert edges["src/shop/models.py"] == ["src/shop/pricing.py"]


def test_javascript_dependencies_resolve_paths_and_index(report: ProjectReport) -> None:
    edges = report.dependencies.edges
    assert edges["web/app.js"] == ["web/lib/helpers.js"]
    assert edges["web/main.js"] == ["web/lib/index.js"]
    assert edges["web/lib/index.js"] == ["web/lib/helpers.js"]


def test_java_wildcard_imports_reach_the_whole_package(report: ProjectReport) -> None:
    edges = report.dependencies.edges
    assert edges["java/com/acme/App.java"] == [
        "java/com/acme/util/Numbers.java",
        "java/com/acme/util/Strings.java",
    ]


def test_cycles_are_detected(report: ProjectReport) -> None:
    assert ["src/shop/models.py", "src/shop/pricing.py"] in report.dependencies.cycles
    assert [
        "java/com/acme/App.java",
        "java/com/acme/util/Numbers.java",
    ] in report.dependencies.cycles


def test_external_dependencies_are_classified(report: ProjectReport) -> None:
    external = {(e.language, e.name): e.kind for e in report.dependencies.external}
    assert external[("python", "requests")] == "third_party"
    assert external[("python", "os")] == "stdlib"
    assert external[("javascript", "react")] == "third_party"
    assert external[("java", "java.util")] == "stdlib"
    assert ("python", "shop") not in external  # internal, not external


def test_insights_flag_complex_and_wide_functions(report: ProjectReport) -> None:
    complex_names = [r.qualified_name for r in report.insights.complex_functions]
    assert complex_names == ["handler"]
    assert report.insights.complex_functions[0].complexity == 13
    assert report.insights.complex_functions[0].rank == "C"
    assert [r.qualified_name for r in report.insights.many_parameters] == ["handler"]
    # ties are broken alphabetically
    assert report.insights.most_imported[:2] == [
        ("src/shop/models.py", 2),
        ("src/shop/pricing.py", 2),
    ]


def test_report_round_trips_through_json(report: ProjectReport) -> None:
    data = json.loads(json.dumps(report.to_dict()))
    restored = ProjectReport.from_dict(data)
    assert restored.to_dict() == report.to_dict()


def test_language_filter_and_exclude(make_project: MakeProject) -> None:
    root = make_project(PY_PROJECT)
    config = AnalysisConfig(languages=frozenset({"python"}), exclude=("*/api.py",))
    report = ProjectAnalyzer(config).analyze(root)
    assert {f.language for f in report.files} == {"python"}
    assert "src/shop/api.py" not in {f.path for f in report.files}


def test_gitignore_is_respected(make_project: MakeProject) -> None:
    root = make_project(
        {
            ".gitignore": "generated/\n*.gen.py\n!keep.gen.py\n",
            **{"a.py": "", "generated/b.py": "", "c.gen.py": "", "keep.gen.py": ""},
        }
    )
    report = ProjectAnalyzer().analyze(root)
    assert sorted(f.path for f in report.files) == ["a.py", "keep.gen.py"]


def test_large_files_are_skipped_with_a_reason(make_project: MakeProject) -> None:
    root = make_project({"big.py": "x = 1\n" * 100, "small.py": "y = 2\n"})
    report = ProjectAnalyzer(AnalysisConfig(max_file_bytes=100)).analyze(root)
    assert [f.path for f in report.files] == ["small.py"]
    assert report.skipped[0].path == "big.py"


def test_analyze_source_in_memory() -> None:
    result = ProjectAnalyzer().analyze_source("def f(x):\n    return x or 1\n", "f.py")
    assert result.functions[0].complexity == 2


def test_missing_root_raises(tmp_path: Path) -> None:
    with pytest.raises(NotADirectoryError):
        ProjectAnalyzer().analyze(tmp_path / "nope")


@pytest.mark.parametrize(
    ("pattern", "path", "is_dir", "expected"),
    [
        ("*.log", "a/b/debug.log", False, True),
        ("/build", "build", True, True),
        ("/build", "src/build", True, False),
        ("docs/**/*.py", "docs/a/b/c.py", False, True),
        ("out/", "out", False, False),  # directory-only pattern
    ],
)
def test_gitignore_patterns(pattern: str, path: str, is_dir: bool, expected: bool) -> None:
    assert GitIgnore([pattern]).ignores(path, is_dir) is expected


def test_find_cycles_handles_self_contained_and_long_chains() -> None:
    chain = {str(i): [str(i + 1)] for i in range(5000)}  # deep: must not recurse
    chain["5000"] = ["0"]
    cycles = find_cycles(chain)
    assert len(cycles) == 1 and len(cycles[0]) == 5001
    assert find_cycles({"a": ["b"], "b": []}) == []


def test_root_folder_can_be_the_package(make_project: MakeProject) -> None:
    """Analyzing `mypkg/` directly must still resolve `import mypkg.core`."""
    parent = make_project(
        {"mypkg/__init__.py": "", "mypkg/core.py": "", "mypkg/api.py": "import mypkg.core\n"}
    )
    report = ProjectAnalyzer().analyze(parent / "mypkg")
    assert report.dependencies.edges["api.py"] == ["core.py"]
    assert not report.dependencies.external


def test_python2_compat_imports_count_as_stdlib(make_project: MakeProject) -> None:
    root = make_project({"m.py": "try:\n    import Queue\nexcept ImportError:\n    import queue\n"})
    kinds = {e.name: e.kind for e in ProjectAnalyzer().analyze(root).dependencies.external}
    assert kinds == {"Queue": "stdlib", "queue": "stdlib"}
