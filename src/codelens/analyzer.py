"""The analysis service: the one entry point every interface calls.

The CLI uses it today; the REST service in stage 2 will call the same
``ProjectAnalyzer.analyze`` and store the returned ``ProjectReport``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from codelens import __version__
from codelens.config import AnalysisConfig
from codelens.discovery import discover_files
from codelens.graph import build_dependency_graph
from codelens.models import FileAnalysis, FunctionRef, Insights, ProjectReport, SkippedFile
from codelens.parsers import registry as default_registry
from codelens.parsers.base import ParserUnavailableError
from codelens.parsers.registry import ParserRegistry

ProgressCallback = Callable[[str], None]


class ProjectAnalyzer:
    def __init__(
        self,
        config: AnalysisConfig | None = None,
        registry: ParserRegistry | None = None,
    ) -> None:
        self.config = config or AnalysisConfig()
        self.registry = registry or default_registry

    def analyze(self, root: str | Path, on_file: ProgressCallback | None = None) -> ProjectReport:
        root_path = Path(root).resolve()
        if not root_path.is_dir():
            raise NotADirectoryError(f"Not a directory: {root_path}")

        report = ProjectReport(
            root=str(root_path),
            generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            codelens_version=__version__,
        )
        for path, language in discover_files(root_path, self.registry, self.config):
            rel = path.relative_to(root_path).as_posix()
            if on_file:
                on_file(rel)
            result = self._analyze_file(path, rel, language)
            if isinstance(result, SkippedFile):
                report.skipped.append(result)
            else:
                report.files.append(result)

        report.dependencies = build_dependency_graph(
            report.files, self.registry, project_name=root_path.name
        )
        report.insights = self._insights(report)
        return report

    def analyze_source(self, source: str | bytes, path: str) -> FileAnalysis:
        """Analyze a single in-memory file (useful for APIs and editors)."""
        parser = self.registry.for_path(path)
        if parser is None:
            raise ValueError(f"No parser for {path!r}")
        data = source.encode("utf-8") if isinstance(source, str) else source
        return parser.parse(data, path)

    # ------------------------------------------------------------------
    def _analyze_file(self, path: Path, rel: str, language: str) -> FileAnalysis | SkippedFile:
        try:
            size = path.stat().st_size
            if size > self.config.max_file_bytes:
                return SkippedFile(rel, f"larger than {self.config.max_file_bytes} bytes")
            source = path.read_bytes()
            if b"\x00" in source[:8192]:
                return SkippedFile(rel, "binary content")
            return self.registry.create(language).parse(source, rel)
        except ParserUnavailableError as exc:
            return SkippedFile(rel, str(exc))
        except OSError as exc:
            return SkippedFile(rel, f"unreadable: {exc.strerror or exc}")

    def _insights(self, report: ProjectReport) -> Insights:
        cfg = self.config
        refs = [
            FunctionRef(
                path=f.path,
                qualified_name=fn.qualified_name,
                start_line=fn.start_line,
                complexity=fn.complexity,
                length=fn.length,
                parameters=fn.parameters,
            )
            for f, fn in report.all_functions
        ]

        def top(items: list[FunctionRef], key: Callable[[FunctionRef], int]) -> list[FunctionRef]:
            return sorted(items, key=lambda r: (-key(r), r.path, r.start_line))[: cfg.top_n]

        def top_counts(counts: dict[str, int]) -> list[tuple[str, int]]:
            ranked = sorted(
                ((p, n) for p, n in counts.items() if n > 0), key=lambda x: (-x[1], x[0])
            )
            return ranked[: cfg.top_n]

        graph = report.dependencies
        return Insights(
            complex_functions=top(
                [r for r in refs if r.complexity > cfg.complexity_threshold], lambda r: r.complexity
            ),
            long_functions=top(
                [r for r in refs if r.length > cfg.function_length_threshold], lambda r: r.length
            ),
            many_parameters=top(
                [r for r in refs if r.parameters > cfg.parameter_threshold], lambda r: r.parameters
            ),
            large_files=top_counts(
                {
                    f.path: f.lines.code
                    for f in report.files
                    if f.lines.code > cfg.file_lines_threshold
                }
            ),
            most_imported=top_counts(graph.fan_in()),
            most_dependent=top_counts(graph.fan_out()),
            syntax_error_files=sorted(f.path for f in report.files if f.has_syntax_errors),
        )
