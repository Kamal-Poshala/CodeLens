from __future__ import annotations

from typing import Any

import pytest
import tree_sitter_python
from tree_sitter import Node

from codelens.models import FileAnalysis, ImportInfo
from codelens.parsers import LanguageParser, ParserRegistry, registry
from codelens.parsers.java_parser import JavaParser
from codelens.parsers.javascript_parser import JavaScriptParser
from codelens.parsers.python_parser import PythonParser


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("a/b.py", PythonParser),
        ("stubs.pyi", PythonParser),
        ("App.java", JavaParser),
        ("web/app.js", JavaScriptParser),
        ("web/App.JSX", JavaScriptParser),
        ("server.mjs", JavaScriptParser),
    ],
)
def test_factory_returns_parser_for_extension(path: str, expected: type) -> None:
    assert isinstance(registry.for_path(path), expected)


def test_unknown_extension_has_no_parser() -> None:
    assert registry.for_path("README.md") is None


def test_parsers_are_created_once_and_reused() -> None:
    assert registry.create("python") is registry.create("python")


def test_unknown_language_raises() -> None:
    with pytest.raises(KeyError):
        registry.create("cobol")


class _ToyParser(LanguageParser):
    """A new language only needs a subclass: this one reuses the Python grammar."""

    name = "toy"
    extensions = (".toy",)
    function_types = frozenset({"function_definition"})

    @classmethod
    def load_grammar(cls) -> Any:
        return tree_sitter_python.language()

    def extract_imports(self, root: Node) -> list[ImportInfo]:
        return []

    def module_keys(self, analysis: FileAnalysis, project_name: str = "") -> list[str]:
        return []

    def import_candidates(self, imp: ImportInfo, analysis: FileAnalysis) -> list[list[str]]:
        return []

    def external_name(self, imp: ImportInfo) -> str | None:
        return None


def test_registering_a_new_language_needs_no_other_changes() -> None:
    fresh = ParserRegistry()
    fresh.register(_ToyParser)
    assert fresh.languages == ["toy"]
    result = fresh.for_path("x.toy").parse(b"def f():\n    pass\n", "x.toy")  # type: ignore[union-attr]
    assert [f.name for f in result.functions] == ["f"]


def test_duplicate_registration_is_rejected() -> None:
    fresh = ParserRegistry()
    fresh.register(_ToyParser)
    with pytest.raises(ValueError, match="already registered"):
        fresh.register(_ToyParser)


def test_extension_conflict_is_rejected() -> None:
    class Clash(_ToyParser):
        name = "clash"

    fresh = ParserRegistry()
    fresh.register(_ToyParser)
    with pytest.raises(ValueError, match="already handled"):
        fresh.register(Clash)
