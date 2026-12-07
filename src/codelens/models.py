"""Language-neutral data model for analysis results.

Every parser produces these objects, and every consumer (reporters, the CLI, and
later the REST service and database layer) reads only these objects. Nothing in
here knows about tree-sitter, so the parsing backend can change without touching
the rest of the system.

All models round-trip through plain dicts (``to_dict`` / ``from_dict``) so they
can be stored as JSON or mapped onto database rows later.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


def complexity_rank(complexity: int) -> str:
    """Map cyclomatic complexity to a letter grade (same bands as radon).

    A: 1-5 simple, B: 6-10 manageable, C: 11-20 complex,
    D: 21-30 very complex, E: 31-40 alarming, F: 41+ untestable.
    """
    for limit, rank in ((5, "A"), (10, "B"), (20, "C"), (30, "D"), (40, "E")):
        if complexity <= limit:
            return rank
    return "F"


@dataclass
class LineStats:
    total: int = 0
    code: int = 0
    comment: int = 0
    blank: int = 0

    def __add__(self, other: LineStats) -> LineStats:
        return LineStats(
            self.total + other.total,
            self.code + other.code,
            self.comment + other.comment,
            self.blank + other.blank,
        )


@dataclass
class FunctionInfo:
    name: str
    qualified_name: str
    start_line: int
    end_line: int
    complexity: int
    parameters: int
    is_method: bool = False
    has_docstring: bool = False

    @property
    def length(self) -> int:
        return self.end_line - self.start_line + 1

    @property
    def rank(self) -> str:
        return complexity_rank(self.complexity)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "length": self.length, "rank": self.rank}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FunctionInfo:
        return cls(**{k: v for k, v in data.items() if k not in ("length", "rank")})


@dataclass
class ClassInfo:
    name: str
    qualified_name: str
    start_line: int
    end_line: int
    bases: list[str] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)
    has_docstring: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ClassInfo:
        return cls(**data)


@dataclass
class ImportInfo:
    """One import statement target.

    ``module`` is the thing being imported as written in the source
    (``os.path``, ``./util``, ``java.util.List``). ``level`` counts leading
    dots for Python relative imports and is 0 otherwise.
    """

    module: str
    line: int
    names: list[str] = field(default_factory=list)
    level: int = 0
    is_wildcard: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ImportInfo:
        return cls(**data)


@dataclass
class FileAnalysis:
    path: str  # POSIX-style, relative to the project root
    language: str
    lines: LineStats = field(default_factory=LineStats)
    functions: list[FunctionInfo] = field(default_factory=list)
    classes: list[ClassInfo] = field(default_factory=list)
    imports: list[ImportInfo] = field(default_factory=list)
    package: str | None = None  # declared namespace (e.g. Java package)
    has_syntax_errors: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "language": self.language,
            "lines": asdict(self.lines),
            "functions": [f.to_dict() for f in self.functions],
            "classes": [c.to_dict() for c in self.classes],
            "imports": [i.to_dict() for i in self.imports],
            "package": self.package,
            "has_syntax_errors": self.has_syntax_errors,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FileAnalysis:
        return cls(
            path=data["path"],
            language=data["language"],
            lines=LineStats(**data["lines"]),
            functions=[FunctionInfo.from_dict(f) for f in data["functions"]],
            classes=[ClassInfo.from_dict(c) for c in data["classes"]],
            imports=[ImportInfo.from_dict(i) for i in data["imports"]],
            package=data.get("package"),
            has_syntax_errors=data.get("has_syntax_errors", False),
        )


@dataclass
class FunctionRef:
    """A pointer to a function somewhere in the project, used in insights."""

    path: str
    qualified_name: str
    start_line: int
    complexity: int
    length: int
    parameters: int

    @property
    def rank(self) -> str:
        return complexity_rank(self.complexity)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "rank": self.rank}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FunctionRef:
        return cls(**{k: v for k, v in data.items() if k != "rank"})


@dataclass
class ExternalDependency:
    name: str
    kind: str  # "stdlib" or "third_party"
    language: str
    import_count: int
    used_by: int  # number of files importing it

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExternalDependency:
        return cls(**data)


@dataclass
class DependencyGraph:
    """Internal file-to-file imports plus external packages used."""

    edges: dict[str, list[str]] = field(default_factory=dict)  # importer -> imported files
    external: list[ExternalDependency] = field(default_factory=list)
    cycles: list[list[str]] = field(default_factory=list)

    def fan_in(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for targets in self.edges.values():
            for target in targets:
                counts[target] = counts.get(target, 0) + 1
        return counts

    def fan_out(self) -> dict[str, int]:
        return {source: len(targets) for source, targets in self.edges.items()}

    def to_dict(self) -> dict[str, Any]:
        return {
            "edges": self.edges,
            "external": [e.to_dict() for e in self.external],
            "cycles": self.cycles,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DependencyGraph:
        return cls(
            edges={k: list(v) for k, v in data["edges"].items()},
            external=[ExternalDependency.from_dict(e) for e in data["external"]],
            cycles=[list(c) for c in data["cycles"]],
        )


@dataclass
class Insights:
    """The "where should I look" part of a report."""

    complex_functions: list[FunctionRef] = field(default_factory=list)
    long_functions: list[FunctionRef] = field(default_factory=list)
    many_parameters: list[FunctionRef] = field(default_factory=list)
    large_files: list[tuple[str, int]] = field(default_factory=list)  # (path, code lines)
    most_imported: list[tuple[str, int]] = field(default_factory=list)  # (path, fan-in)
    most_dependent: list[tuple[str, int]] = field(default_factory=list)  # (path, fan-out)
    syntax_error_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "complex_functions": [f.to_dict() for f in self.complex_functions],
            "long_functions": [f.to_dict() for f in self.long_functions],
            "many_parameters": [f.to_dict() for f in self.many_parameters],
            "large_files": [{"path": p, "code_lines": n} for p, n in self.large_files],
            "most_imported": [{"path": p, "imported_by": n} for p, n in self.most_imported],
            "most_dependent": [{"path": p, "imports": n} for p, n in self.most_dependent],
            "syntax_error_files": self.syntax_error_files,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Insights:
        return cls(
            complex_functions=[FunctionRef.from_dict(f) for f in data["complex_functions"]],
            long_functions=[FunctionRef.from_dict(f) for f in data["long_functions"]],
            many_parameters=[FunctionRef.from_dict(f) for f in data["many_parameters"]],
            large_files=[(d["path"], d["code_lines"]) for d in data["large_files"]],
            most_imported=[(d["path"], d["imported_by"]) for d in data["most_imported"]],
            most_dependent=[(d["path"], d["imports"]) for d in data["most_dependent"]],
            syntax_error_files=list(data["syntax_error_files"]),
        )


@dataclass
class LanguageSummary:
    language: str
    files: int = 0
    lines: LineStats = field(default_factory=LineStats)
    functions: int = 0
    classes: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "files": self.files,
            "lines": asdict(self.lines),
            "functions": self.functions,
            "classes": self.classes,
        }


@dataclass
class SkippedFile:
    path: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProjectReport:
    root: str
    generated_at: str
    codelens_version: str
    files: list[FileAnalysis] = field(default_factory=list)
    dependencies: DependencyGraph = field(default_factory=DependencyGraph)
    insights: Insights = field(default_factory=Insights)
    skipped: list[SkippedFile] = field(default_factory=list)

    # ---- derived views -------------------------------------------------
    @property
    def total_lines(self) -> LineStats:
        total = LineStats()
        for f in self.files:
            total = total + f.lines
        return total

    @property
    def all_functions(self) -> list[tuple[FileAnalysis, FunctionInfo]]:
        return [(f, fn) for f in self.files for fn in f.functions]

    def by_language(self) -> list[LanguageSummary]:
        summaries: dict[str, LanguageSummary] = {}
        for f in self.files:
            s = summaries.setdefault(f.language, LanguageSummary(f.language))
            s.files += 1
            s.lines = s.lines + f.lines
            s.functions += len(f.functions)
            s.classes += len(f.classes)
        return sorted(summaries.values(), key=lambda s: s.lines.code, reverse=True)

    def average_complexity(self) -> float:
        fns = self.all_functions
        return sum(fn.complexity for _, fn in fns) / len(fns) if fns else 0.0

    def documentation_coverage(self) -> float:
        """Share of functions and classes that carry a docstring / doc comment."""
        items = [fn.has_docstring for _, fn in self.all_functions]
        items += [c.has_docstring for f in self.files for c in f.classes]
        return sum(items) / len(items) if items else 0.0

    def summary(self) -> dict[str, Any]:
        lines = self.total_lines
        return {
            "files": len(self.files),
            "lines": asdict(lines),
            "functions": len(self.all_functions),
            "classes": sum(len(f.classes) for f in self.files),
            "average_complexity": round(self.average_complexity(), 2),
            "documentation_coverage": round(self.documentation_coverage(), 3),
            "languages": [s.to_dict() for s in self.by_language()],
        }

    # ---- serialization -------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "generated_at": self.generated_at,
            "codelens_version": self.codelens_version,
            "summary": self.summary(),
            "insights": self.insights.to_dict(),
            "dependencies": self.dependencies.to_dict(),
            "files": [f.to_dict() for f in self.files],
            "skipped": [s.to_dict() for s in self.skipped],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProjectReport:
        return cls(
            root=data["root"],
            generated_at=data["generated_at"],
            codelens_version=data["codelens_version"],
            files=[FileAnalysis.from_dict(f) for f in data["files"]],
            dependencies=DependencyGraph.from_dict(data["dependencies"]),
            insights=Insights.from_dict(data["insights"]),
            skipped=[SkippedFile(**s) for s in data["skipped"]],
        )
