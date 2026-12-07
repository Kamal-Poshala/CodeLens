from __future__ import annotations

import posixpath
from typing import Any

from tree_sitter import Node

from codelens.models import FileAnalysis, ImportInfo
from codelens.parsers.base import LanguageParser, node_text
from codelens.parsers.registry import registry

_JDK_PREFIXES = ("java.", "javax.", "jdk.", "sun.", "com.sun.")
_TYPE_LIST_PARENTS = frozenset({"superclass", "super_interfaces", "extends_interfaces"})


@registry.register
class JavaParser(LanguageParser):
    name = "java"
    extensions = (".java",)

    function_types = frozenset(
        {"method_declaration", "constructor_declaration", "compact_constructor_declaration"}
    )
    class_types = frozenset(
        {
            "class_declaration",
            "interface_declaration",
            "enum_declaration",
            "record_declaration",
            "annotation_type_declaration",
        }
    )
    decision_types = frozenset(
        {
            "if_statement",
            "for_statement",
            "enhanced_for_statement",
            "while_statement",
            "do_statement",
            "catch_clause",
            "ternary_expression",
        }
    )
    non_parameter_types = frozenset({"receiver_parameter"})

    @classmethod
    def load_grammar(cls) -> Any:
        import tree_sitter_java

        return tree_sitter_java.language()

    # ---- structure ------------------------------------------------------
    def is_decision(self, node: Node) -> bool:
        if node.type == "switch_label":
            # `case X:` and `case X ->` add a path; `default` does not
            return bool(node.children) and node.children[0].type != "default"
        return super().is_decision(node)

    def class_bases(self, node: Node) -> list[str]:
        bases: list[str] = []
        for child in node.named_children:
            if child.type not in _TYPE_LIST_PARENTS:
                continue
            for item in child.named_children:
                if item.type == "type_list":
                    bases += [node_text(t) for t in item.named_children]
                else:
                    bases.append(node_text(item))
        return bases

    # ---- imports --------------------------------------------------------
    def extract_package(self, root: Node) -> str | None:
        for child in root.named_children:
            if child.type == "package_declaration":
                for part in child.named_children:
                    if part.type in ("scoped_identifier", "identifier"):
                        return node_text(part)
        return None

    def extract_imports(self, root: Node) -> list[ImportInfo]:
        imports: list[ImportInfo] = []
        for node in root.named_children:
            if node.type != "import_declaration":
                continue
            target = next(
                (c for c in node.named_children if c.type in ("scoped_identifier", "identifier")),
                None,
            )
            if target is None:
                continue
            module = node_text(target)
            is_static = any(c.type == "static" for c in node.children)
            wildcard = any(c.type == "asterisk" for c in node.named_children)
            names: list[str] = []
            if is_static and not wildcard and "." in module:
                # `import static a.b.C.member` depends on class a.b.C
                module, member = module.rsplit(".", 1)
                names = [member]
            imports.append(
                ImportInfo(
                    module=module,
                    line=node.start_point[0] + 1,
                    names=names,
                    is_wildcard=wildcard,
                )
            )
        return imports

    # ---- dependency resolution -----------------------------------------
    def module_keys(self, analysis: FileAnalysis, project_name: str = "") -> list[str]:
        class_name = posixpath.splitext(posixpath.basename(analysis.path))[0]
        if analysis.package:
            return [f"{analysis.package}.{class_name}", f"{analysis.package}.*"]
        return [class_name, "*"]

    def import_candidates(self, imp: ImportInfo, analysis: FileAnalysis) -> list[list[str]]:
        if imp.is_wildcard:
            # `import a.b.*` is a package, or the nested types of class a.b
            return [[f"{imp.module}.*", imp.module]]
        candidates = [imp.module]
        if "." in imp.module:
            candidates.append(imp.module.rsplit(".", 1)[0])  # nested class a.B.Inner -> a.B
        return [candidates]

    def external_name(self, imp: ImportInfo) -> str | None:
        parts = imp.module.split(".")
        if imp.module.startswith(_JDK_PREFIXES):
            return ".".join(parts[:2])
        return ".".join(parts[:2]) if len(parts) > 2 else imp.module

    def classify_external(self, name: str) -> str:
        return "stdlib" if (name + ".").startswith(_JDK_PREFIXES) else "third_party"
