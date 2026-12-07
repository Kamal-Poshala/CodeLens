from __future__ import annotations

import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest

from codelens.models import FileAnalysis
from codelens.parsers import registry


@pytest.fixture
def parse() -> Callable[[str, str], FileAnalysis]:
    """Parse a snippet as if it lived at ``path``."""

    def _parse(path: str, source: str) -> FileAnalysis:
        parser = registry.for_path(path)
        assert parser is not None, f"no parser for {path}"
        return parser.parse(textwrap.dedent(source).encode(), path)

    return _parse


@pytest.fixture
def make_project(tmp_path: Path) -> Callable[[dict[str, str]], Path]:
    """Write ``{relative_path: source}`` into a temporary project folder."""

    def _make(files: dict[str, str]) -> Path:
        for rel, content in files.items():
            target = tmp_path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(textwrap.dedent(content), encoding="utf-8")
        return tmp_path

    return _make
