from __future__ import annotations

import posixpath
from typing import Any

from tree_sitter import Node

from codelens.models import FileAnalysis, ImportInfo
from codelens.parsers.base import LanguageParser, node_text
from codelens.parsers.registry import registry

_NODE_BUILTINS = frozenset(
    [
        "assert",
        "async_hooks",
        "buffer",
        "child_process",
        "cluster",
        "console",
        "constants",
        "crypto",
        "dgram",
        "diagnostics_channel",
        "dns",
        "domain",
        "events",
        "fs",
        "http",
        "http2",
        "https",
        "inspector",
        "module",
        "net",
        "os",
        "path",
        "perf_hooks",
        "process",
        "punycode",
        "querystring",
        "readline",
        "repl",
        "stream",
        "string_decoder",
        "sys",
        "timers",
        "tls",
        "trace_events",
        "tty",
        "url",
        "util",
        "v8",
        "vm",
        "wasi",
        "worker_threads",
        "zlib",
    ]
)

# Expression-style functions only count as named functions in these positions;
# inline callbacks (`items.map(x => x * 2)`) stay part of their enclosing function.
_NAMING_PARENTS = frozenset(
    {"variable_declarator", "assignment_expression", "pair", "field_definition"}
)
_EXPRESSION_FUNCTIONS = frozenset(
    {"arrow_function", "function_expression", "function", "generator_function"}
)


def _string_value(node: Node | None) -> str | None:
    if node is None or node.type not in ("string", "template_string"):
        return None
    fragments = [c for c in node.named_children if c.type == "string_fragment"]
    if node.type == "template_string" and len(node.named_children) != len(fragments):
        return None  # has ${...} substitutions; not a static path
    return "".join(node_text(f) for f in fragments)


@registry.register
class JavaScriptParser(LanguageParser):
    name = "javascript"
    extensions = (".js", ".jsx", ".mjs", ".cjs")

    function_types = frozenset(
        {"function_declaration", "generator_function_declaration", "method_definition"}
        | _EXPRESSION_FUNCTIONS
    )
    class_types = frozenset({"class_declaration", "class"})
    decision_types = frozenset(
        {
            "if_statement",
            "for_statement",
            "for_in_statement",  # also covers for...of
            "while_statement",
            "do_statement",
            "catch_clause",
            "ternary_expression",
            "switch_case",  # `default` is a separate node type and is not counted
        }
    )
    boolean_operators = frozenset({"&&", "||", "??"})
    declaration_wrappers = frozenset(
        {"export_statement", "variable_declarator", "lexical_declaration", "variable_declaration"}
    )

    @classmethod
    def load_grammar(cls) -> Any:
        import tree_sitter_javascript

        return tree_sitter_javascript.language()

    # ---- structure ------------------------------------------------------
    def is_function(self, node: Node) -> bool:
        if node.type not in self.function_types:
            return False
        if node.type in _EXPRESSION_FUNCTIONS:
            parent = node.parent
            return parent is not None and parent.type in _NAMING_PARENTS
        return True

    def function_name(self, node: Node) -> str:
        own = node.child_by_field_name("name")
        if own is not None:
            return node_text(own)
        parent = node.parent
        if parent is not None:
            field = {
                "variable_declarator": "name",
                "assignment_expression": "left",
                "pair": "key",
                "field_definition": "property",
            }.get(parent.type)
            if field:
                return node_text(parent.child_by_field_name(field)) or "<anonymous>"
        return "<anonymous>"

    def class_bases(self, node: Node) -> list[str]:
        for child in node.named_children:
            if child.type == "class_heritage":
                return [node_text(c) for c in child.named_children]
        return []

    def parameter_count(self, node: Node, is_method: bool) -> int:
        if node.child_by_field_name("parameter") is not None:  # `x => ...`
            return 1
        return super().parameter_count(node, is_method)

    # ---- imports --------------------------------------------------------
    def extract_imports(self, root: Node) -> list[ImportInfo]:
        imports: list[ImportInfo] = []
        stack = [root]
        while stack:
            node = stack.pop()
            line = node.start_point[0] + 1
            if node.type in ("import_statement", "export_statement"):
                source = _string_value(node.child_by_field_name("source"))
                if source is not None:
                    imports.append(
                        ImportInfo(
                            module=source,
                            line=line,
                            names=self._imported_names(node),
                            is_wildcard=any(c.type == "*" for c in node.children),
                        )
                    )
            elif node.type == "call_expression":
                func = node.child_by_field_name("function")
                args = node.child_by_field_name("arguments")
                if (
                    func is not None
                    and args is not None
                    and (func.type == "import" or node_text(func) == "require")
                    and args.named_children
                ):
                    source = _string_value(args.named_children[0])
                    if source is not None:
                        imports.append(ImportInfo(module=source, line=line))
            stack.extend(reversed(node.named_children))
        return imports

    @staticmethod
    def _imported_names(node: Node) -> list[str]:
        names: list[str] = []
        for clause in node.named_children:
            if clause.type != "import_clause":
                continue
            for item in clause.named_children:
                if item.type == "identifier":
                    names.append("default")
                elif item.type == "namespace_import":
                    names.append("*")
                elif item.type == "named_imports":
                    names += [
                        node_text(spec.child_by_field_name("name"))
                        for spec in item.named_children
                        if spec.type == "import_specifier"
                    ]
        return names

    # ---- dependency resolution -----------------------------------------
    def module_keys(self, analysis: FileAnalysis, project_name: str = "") -> list[str]:
        stem, _ = posixpath.splitext(analysis.path)
        keys = [analysis.path, stem]
        if posixpath.basename(stem) == "index":
            keys.append(posixpath.dirname(stem) or ".")
        return keys

    def import_candidates(self, imp: ImportInfo, analysis: FileAnalysis) -> list[list[str]]:
        if not imp.module.startswith("."):
            return []  # bare specifiers are packages; absolute paths are out of scope
        target = posixpath.normpath(posixpath.join(posixpath.dirname(analysis.path), imp.module))
        if target.startswith(".."):
            return []
        # "./util" matches util.js by stem, "./util.js" by full path, "./lib" lib/index.js
        return [[target]]

    def external_name(self, imp: ImportInfo) -> str | None:
        module = imp.module
        if not module or module.startswith((".", "/")):
            return None
        parts = module.split("/")
        return "/".join(parts[:2]) if module.startswith("@") else parts[0]

    def classify_external(self, name: str) -> str:
        if name.startswith("node:") or name in _NODE_BUILTINS:
            return "stdlib"
        return "third_party"
