"""The abstract parser every language implements.

``LanguageParser`` is a template: it owns the tree-sitter plumbing, the tree
walk, line counting and cyclomatic complexity, and it asks the subclass only
for the language-specific facts (which node types are functions, how imports
look, how names are spelled). A new language is one subclass with a handful of
class attributes and a few small hook methods.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

from tree_sitter import Language, Node, Parser

from codelens.models import ClassInfo, FileAnalysis, FunctionInfo, ImportInfo, LineStats


def node_text(node: Node | None) -> str:
    if node is None or node.text is None:
        return ""
    return node.text.decode("utf-8", errors="replace")


class ParserUnavailableError(RuntimeError):
    """Raised when a language's grammar package is not installed."""


class LanguageParser(ABC):
    # ---- identity (required) ------------------------------------------
    name: ClassVar[str]
    extensions: ClassVar[tuple[str, ...]]

    # ---- syntax facts (override per language) -------------------------
    function_types: ClassVar[frozenset[str]] = frozenset()
    class_types: ClassVar[frozenset[str]] = frozenset()
    #: node types that each add one independent path through the code
    decision_types: ClassVar[frozenset[str]] = frozenset()
    #: binary-expression node types whose operator may short-circuit
    boolean_expression_types: ClassVar[frozenset[str]] = frozenset({"binary_expression"})
    boolean_operators: ClassVar[frozenset[str]] = frozenset({"&&", "||"})
    #: parameter-list children that are syntax, not parameters
    non_parameter_types: ClassVar[frozenset[str]] = frozenset()

    def __init__(self) -> None:
        try:
            grammar = self.load_grammar()
        except ImportError as exc:  # pragma: no cover - depends on environment
            raise ParserUnavailableError(
                f"Grammar for {self.name} is not installed: {exc}"
            ) from exc
        self._language = Language(grammar)
        self._parser = Parser(self._language)

    @classmethod
    @abstractmethod
    def load_grammar(cls) -> Any:
        """Return the tree-sitter language pointer (e.g. ``tree_sitter_python.language()``)."""

    # ==================================================================
    # Public entry point
    # ==================================================================
    def parse(self, source: bytes, path: str) -> FileAnalysis:
        tree = self._parser.parse(source)
        root = tree.root_node
        analysis = FileAnalysis(path=path, language=self.name)
        analysis.lines = self.count_lines(source, root)
        analysis.has_syntax_errors = root.has_error
        self._collect_definitions(root, analysis)
        analysis.imports = self.extract_imports(root)
        analysis.package = self.extract_package(root)
        return analysis

    # ==================================================================
    # Structure: functions and classes
    # ==================================================================
    def _collect_definitions(self, root: Node, analysis: FileAnalysis) -> None:
        # Iterative pre-order walk: deep syntax trees must not hit Python's
        # recursion limit. Each stack entry carries the enclosing scope names
        # and the class that directly owns any function found below it.
        stack: list[tuple[Node, tuple[str, ...], ClassInfo | None]] = [(root, (), None)]
        while stack:
            node, scope, owner = stack.pop()
            child_scope, child_owner = scope, owner

            if node.type in self.class_types:
                cls = self._build_class(node, scope)
                analysis.classes.append(cls)
                child_scope, child_owner = (*scope, cls.name), cls
            elif self.is_function(node):
                fn = self._build_function(node, scope, owner)
                analysis.functions.append(fn)
                if owner is not None:
                    owner.methods.append(fn.name)
                # functions nested in a method are closures, not methods
                child_scope, child_owner = (*scope, fn.name), None

            for child in reversed(node.named_children):
                stack.append((child, child_scope, child_owner))

    def _build_function(
        self, node: Node, scope: tuple[str, ...], owner: ClassInfo | None
    ) -> FunctionInfo:
        name = self.function_name(node)
        return FunctionInfo(
            name=name,
            qualified_name=".".join((*scope, name)),
            start_line=node.start_point[0] + 1,
            end_line=node.end_point[0] + 1,
            complexity=self.cyclomatic_complexity(node),
            parameters=self.parameter_count(node, is_method=owner is not None),
            is_method=owner is not None,
            has_docstring=self.has_docstring(node),
        )

    def _build_class(self, node: Node, scope: tuple[str, ...]) -> ClassInfo:
        name = self.class_name(node)
        return ClassInfo(
            name=name,
            qualified_name=".".join((*scope, name)),
            start_line=node.start_point[0] + 1,
            end_line=node.end_point[0] + 1,
            bases=self.class_bases(node),
            has_docstring=self.has_docstring(node),
        )

    # ---- hooks with sensible defaults --------------------------------
    def is_function(self, node: Node) -> bool:
        return node.type in self.function_types

    def function_name(self, node: Node) -> str:
        return node_text(node.child_by_field_name("name")) or "<anonymous>"

    def class_name(self, node: Node) -> str:
        return node_text(node.child_by_field_name("name")) or "<anonymous>"

    def class_bases(self, node: Node) -> list[str]:
        return []

    def parameter_count(self, node: Node, is_method: bool) -> int:
        params = node.child_by_field_name("parameters")
        if params is None:
            return 0
        return sum(
            1
            for child in params.named_children
            if child.type not in self.non_parameter_types and not self.is_comment(child)
        )

    def has_docstring(self, node: Node) -> bool:
        """Default: a ``/** ... */`` doc comment directly above the definition."""
        target = node
        # `export function f` / annotated declarations: the comment sits above the wrapper
        while target.parent is not None and target.parent.type in self.declaration_wrappers:
            target = target.parent
        prev = target.prev_named_sibling
        return (
            prev is not None
            and self.is_comment(prev)
            and node_text(prev).startswith("/**")
            and prev.end_point[0] >= target.start_point[0] - 1
        )

    declaration_wrappers: ClassVar[frozenset[str]] = frozenset()

    # ==================================================================
    # Metrics
    # ==================================================================
    def cyclomatic_complexity(self, function_node: Node) -> int:
        """McCabe complexity: 1 + number of decision points in the body.

        Nested functions and classes are skipped; they are measured on their own.
        """
        complexity = 1
        stack = list(function_node.named_children)
        while stack:
            node = stack.pop()
            if self.is_function(node) or node.type in self.class_types:
                continue
            if self.is_decision(node):
                complexity += 1
            stack.extend(node.named_children)
        return complexity

    def is_decision(self, node: Node) -> bool:
        if node.type in self.decision_types:
            return True
        if node.type in self.boolean_expression_types:
            operator = node.child_by_field_name("operator")
            return operator is not None and operator.type in self.boolean_operators
        return False

    @staticmethod
    def is_comment(node: Node) -> bool:
        return node.type.endswith("comment")

    def count_lines(self, source: bytes, root: Node) -> LineStats:
        """Classify each physical line as code, comment-only or blank.

        A line is *code* if any non-comment token touches it (multi-line strings
        count as code), *comment* if only comments touch it, else *blank*.
        """
        text_lines = source.decode("utf-8", errors="replace").splitlines()
        total = len(text_lines)
        code_rows: set[int] = set()
        comment_rows: set[int] = set()

        stack = [root]
        while stack:
            node = stack.pop()
            if self.is_comment(node):
                comment_rows.update(range(node.start_point[0], node.end_point[0] + 1))
                continue
            if node.child_count == 0:
                if node.start_point != node.end_point:  # skip zero-width tokens
                    code_rows.update(range(node.start_point[0], node.end_point[0] + 1))
                continue
            stack.extend(node.children)

        blank = sum(1 for line in text_lines if not line.strip())
        code = sum(1 for row in code_rows if row < total)
        comment = sum(1 for row in comment_rows - code_rows if row < total)
        return LineStats(total=total, code=code, comment=comment, blank=blank)

    # ==================================================================
    # Imports and dependency resolution
    # ==================================================================
    @abstractmethod
    def extract_imports(self, root: Node) -> list[ImportInfo]:
        """Return every import found in the file."""

    def extract_package(self, root: Node) -> str | None:
        return None

    @abstractmethod
    def module_keys(self, analysis: FileAnalysis, project_name: str = "") -> list[str]:
        """Names other files in the same language may use to import this file.

        ``project_name`` is the name of the analyzed root folder, for languages
        where the root itself can be part of an import path.
        """

    @abstractmethod
    def import_candidates(self, imp: ImportInfo, analysis: FileAnalysis) -> list[list[str]]:
        """Module keys an import might refer to.

        Each inner list is one independent target (``from pkg import a, b``
        has two), with candidate keys ordered most specific first; the first
        key that exists in the project wins for that target.
        """

    @abstractmethod
    def external_name(self, imp: ImportInfo) -> str | None:
        """Package name for an import that is not part of the project, or None to ignore it."""

    def classify_external(self, name: str) -> str:
        """'stdlib' or 'third_party'."""
        return "third_party"

    @property
    def dependency_namespace(self) -> str:
        """Files can only import each other inside the same namespace."""
        return self.name
