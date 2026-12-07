from __future__ import annotations

import posixpath
import sys
from typing import Any

from tree_sitter import Node

from codelens.models import FileAnalysis, ImportInfo
from codelens.parsers.base import LanguageParser, node_text
from codelens.parsers.registry import registry

# Modules removed from the stdlib, or Python 2 names still found in compatibility
# shims (`try: import Queue except ImportError: import queue`).
_LEGACY_STDLIB = frozenset(
    [
        "__builtin__",
        "_abcoll",
        "dummy_thread",
        "htmlentitydefs",
        "thread",
        "xmlrpclib",
        "ConfigParser",
        "Cookie",
        "HTMLParser",
        "Queue",
        "SocketServer",
        "StringIO",
        "Tkinter",
        "UserDict",
        "asynchat",
        "asyncore",
        "cPickle",
        "cStringIO",
        "cgi",
        "cgitb",
        "commands",
        "crypt",
        "distutils",
        "dummy_threading",
        "httplib",
        "imp",
        "imghdr",
        "lib2to3",
        "mailcap",
        "nntplib",
        "pipes",
        "smtpd",
        "sndhdr",
        "telnetlib",
        "urllib2",
        "urlparse",
        "uu",
        "xdrlib",
    ]
)
_STDLIB = frozenset(getattr(sys, "stdlib_module_names", ())) | _LEGACY_STDLIB | {"__future__"}


@registry.register
class PythonParser(LanguageParser):
    name = "python"
    extensions = (".py", ".pyi")

    function_types = frozenset({"function_definition"})
    class_types = frozenset({"class_definition"})
    decision_types = frozenset(
        {
            "if_statement",
            "elif_clause",
            "for_statement",
            "while_statement",
            "except_clause",
            "except_group_clause",
            "conditional_expression",  # a if cond else b
            "boolean_operator",  # and / or
            "for_in_clause",  # comprehension loops
            "if_clause",  # comprehension filters
            "case_clause",  # match statement
        }
    )
    boolean_expression_types = frozenset()
    non_parameter_types = frozenset({"keyword_separator", "positional_separator"})

    @classmethod
    def load_grammar(cls) -> Any:
        import tree_sitter_python

        return tree_sitter_python.language()

    # ---- structure ------------------------------------------------------
    def parameter_count(self, node: Node, is_method: bool) -> int:
        count = super().parameter_count(node, is_method)
        params = node.child_by_field_name("parameters")
        if is_method and params is not None and params.named_children:
            first = params.named_children[0]
            if first.type == "identifier" and node_text(first) in ("self", "cls"):
                count -= 1
        return count

    def has_docstring(self, node: Node) -> bool:
        body = node.child_by_field_name("body")
        if body is None:
            return False
        for child in body.named_children:
            if self.is_comment(child):
                continue
            return (
                child.type == "expression_statement"
                and child.named_child_count == 1
                and child.named_children[0].type == "string"
            )
        return False

    def class_bases(self, node: Node) -> list[str]:
        supers = node.child_by_field_name("superclasses")
        if supers is None:
            return []
        return [node_text(c) for c in supers.named_children if c.type != "keyword_argument"]

    # ---- imports --------------------------------------------------------
    def extract_imports(self, root: Node) -> list[ImportInfo]:
        imports: list[ImportInfo] = []
        stack = [root]
        while stack:
            node = stack.pop()
            line = node.start_point[0] + 1
            if node.type == "import_statement":
                for target in node.children_by_field_name("name"):
                    imports.append(ImportInfo(module=self._dotted(target), line=line))
            elif node.type == "import_from_statement":
                imports.append(self._from_import(node, line))
            else:
                stack.extend(reversed(node.named_children))
        return imports

    def _from_import(self, node: Node, line: int) -> ImportInfo:
        module_node = node.child_by_field_name("module_name")
        level, module = 0, ""
        if module_node is not None and module_node.type == "relative_import":
            for child in module_node.named_children:
                if child.type == "import_prefix":
                    level = len(node_text(child).strip())
                elif child.type == "dotted_name":
                    module = node_text(child)
        else:
            module = node_text(module_node)
        names = [self._dotted(n) for n in node.children_by_field_name("name")]
        wildcard = any(c.type == "wildcard_import" for c in node.named_children)
        return ImportInfo(module=module, line=line, names=names, level=level, is_wildcard=wildcard)

    @staticmethod
    def _dotted(node: Node) -> str:
        if node.type == "aliased_import":
            return node_text(node.child_by_field_name("name"))
        return node_text(node)

    # ---- dependency resolution -----------------------------------------
    @staticmethod
    def _module_parts(path: str) -> list[str]:
        stem, _ = posixpath.splitext(path)
        parts = stem.split("/")
        if parts[-1] == "__init__":
            parts.pop()
        return parts

    def module_keys(self, analysis: FileAnalysis, project_name: str = "") -> list[str]:
        # src/pkg/mod.py may be imported as src.pkg.mod, pkg.mod or mod depending
        # on where the project's import root is, so register every suffix.
        parts = self._module_parts(analysis.path)
        if project_name:
            # the root folder may itself be the package (analyzing `requests/` directly)
            parts = [project_name, *parts]
        return [".".join(parts[i:]) for i in range(len(parts))]

    def import_candidates(self, imp: ImportInfo, analysis: FileAnalysis) -> list[list[str]]:
        if imp.level:
            package = analysis.path.split("/")[:-1]
            up = imp.level - 1
            if up > len(package):
                return []
            base = package[: len(package) - up] if up else package
            module_parts = [*base, *imp.module.split(".")] if imp.module else base
        else:
            module_parts = imp.module.split(".")

        def prefixes(parts: list[str]) -> list[str]:
            return [".".join(parts[:i]) for i in range(len(parts), 0, -1)]

        if imp.names and not imp.is_wildcard:
            # `from pkg import a` may import submodule pkg.a or a name defined in pkg
            return [[".".join([*module_parts, n]), *prefixes(module_parts)] for n in imp.names]
        return [prefixes(module_parts)] if module_parts else []

    def external_name(self, imp: ImportInfo) -> str | None:
        if imp.level or not imp.module:
            return None
        return imp.module.split(".")[0]

    def classify_external(self, name: str) -> str:
        return "stdlib" if name in _STDLIB else "third_party"
