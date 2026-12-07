"""Build the project's dependency graph from parsed imports."""

from __future__ import annotations

from collections import defaultdict

from codelens.models import DependencyGraph, ExternalDependency, FileAnalysis
from codelens.parsers.registry import ParserRegistry


def build_dependency_graph(
    files: list[FileAnalysis], registry: ParserRegistry, project_name: str = ""
) -> DependencyGraph:
    # 1. Index every file under every name it can be imported by.
    index: dict[tuple[str, str], set[str]] = defaultdict(set)
    for analysis in files:
        parser = registry.create(analysis.language)
        for key in parser.module_keys(analysis, project_name):
            index[(parser.dependency_namespace, key)].add(analysis.path)

    # 2. Resolve each import to project files, or record it as external.
    edges: dict[str, set[str]] = {}
    external_counts: dict[tuple[str, str], int] = defaultdict(int)
    external_users: dict[tuple[str, str], set[str]] = defaultdict(set)

    for analysis in files:
        parser = registry.create(analysis.language)
        namespace = parser.dependency_namespace
        targets: set[str] = set()
        for imp in analysis.imports:
            resolved_any = False
            for group in parser.import_candidates(imp, analysis):
                for key in group:
                    matches = index.get((namespace, key))
                    if not matches:
                        continue
                    # A non-wildcard import naming several files is ambiguous
                    # (e.g. two `utils.py` reached by suffix); don't guess.
                    if len(matches) == 1 or imp.is_wildcard:
                        targets |= matches
                    resolved_any = True
                    break
            if not resolved_any:
                name = parser.external_name(imp)
                if name:
                    ext_key = (analysis.language, name)
                    external_counts[ext_key] += 1
                    external_users[ext_key].add(analysis.path)
        targets.discard(analysis.path)
        edges[analysis.path] = targets

    external = [
        ExternalDependency(
            name=name,
            kind=registry.create(language).classify_external(name),
            language=language,
            import_count=count,
            used_by=len(external_users[(language, name)]),
        )
        for (language, name), count in external_counts.items()
    ]
    external.sort(key=lambda e: (-e.used_by, -e.import_count, e.name))

    sorted_edges = {src: sorted(dst) for src, dst in sorted(edges.items())}
    return DependencyGraph(edges=sorted_edges, external=external, cycles=find_cycles(sorted_edges))


def find_cycles(edges: dict[str, list[str]]) -> list[list[str]]:
    """Strongly connected components with more than one file (Tarjan, iterative).

    Each component is a group of files that all import each other, directly or
    indirectly: a circular dependency.
    """
    index_of: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    components: list[list[str]] = []
    counter = 0

    nodes = set(edges) | {t for targets in edges.values() for t in targets}
    for start in sorted(nodes):
        if start in index_of:
            continue
        work: list[tuple[str, int]] = [(start, 0)]
        while work:
            node, child_i = work.pop()
            if child_i == 0:
                index_of[node] = lowlink[node] = counter
                counter += 1
                stack.append(node)
                on_stack.add(node)
            children = edges.get(node, [])
            if child_i < len(children):
                work.append((node, child_i + 1))
                child = children[child_i]
                if child not in index_of:
                    work.append((child, 0))
                elif child in on_stack:
                    lowlink[node] = min(lowlink[node], index_of[child])
                continue
            # all children done
            if lowlink[node] == index_of[node]:
                component = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                if len(component) > 1:
                    components.append(sorted(component))
            if work:
                parent = work[-1][0]
                lowlink[parent] = min(lowlink[parent], lowlink[node])
    components.sort(key=lambda c: (-len(c), c))
    return components
