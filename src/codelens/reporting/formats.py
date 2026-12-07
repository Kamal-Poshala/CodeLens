from __future__ import annotations

import json

from codelens.models import FunctionRef, ProjectReport
from codelens.reporting.base import Reporter, register_reporter, table


@register_reporter
class JsonReporter(Reporter):
    format_name = "json"
    file_extension = ".json"

    def render(self, report: ProjectReport) -> str:
        return json.dumps(report.to_dict(), indent=2)


def _pct(value: float) -> str:
    return f"{value * 100:.0f}%"


def _fn_rows(refs: list[FunctionRef], metric: str) -> list[list[str]]:
    return [
        [
            str(getattr(r, metric)),
            r.rank if metric == "complexity" else str(r.complexity),
            r.qualified_name,
            f"{r.path}:{r.start_line}",
        ]
        for r in refs
    ]


def _heading(title: str) -> list[str]:
    return ["", title, "=" * len(title)]


@register_reporter
class TextReporter(Reporter):
    """Human-readable terminal output (ASCII only, safe on any console)."""

    format_name = "text"
    file_extension = ".txt"

    def render(self, report: ProjectReport) -> str:
        sections = (
            self._overview,
            self._languages,
            self._hotspots,
            self._connections,
            self._skipped,
        )
        out = [
            f"CodeLens report for {report.root}",
            f"Generated {report.generated_at} by CodeLens {report.codelens_version}",
        ]
        for section in sections:
            out += section(report)
        return "\n".join(out) + "\n"

    @staticmethod
    def _overview(report: ProjectReport) -> list[str]:
        s = report.summary()
        lines = report.total_lines
        skipped = f" ({len(report.skipped)} skipped)" if report.skipped else ""
        return [
            *_heading("Overview"),
            f"Files analyzed:   {s['files']}{skipped}",
            f"Lines:            {lines.total} total, {lines.code} code, "
            f"{lines.comment} comment, {lines.blank} blank",
            f"Functions:        {s['functions']} (average complexity {s['average_complexity']})",
            f"Classes:          {s['classes']}",
            f"Documented:       {_pct(s['documentation_coverage'])} of functions and classes",
        ]

    @staticmethod
    def _languages(report: ProjectReport) -> list[str]:
        if not report.files:
            return []
        rows = [
            [
                lang.language,
                str(lang.files),
                str(lang.lines.code),
                str(lang.lines.comment),
                str(lang.functions),
                str(lang.classes),
            ]
            for lang in report.by_language()
        ]
        headers = ["Language", "Files", "Code", "Comment", "Functions", "Classes"]
        return [*_heading("Languages"), *table(headers, rows, align="lrrrrr")]

    @staticmethod
    def _hotspots(report: ProjectReport) -> list[str]:
        ins = report.insights
        function_lists = (
            (
                "Most complex functions (cyclomatic complexity):",
                "CC",
                "Rank",
                ins.complex_functions,
                "complexity",
            ),
            ("Longest functions (lines):", "Lines", "CC", ins.long_functions, "length"),
            ("Functions with many parameters:", "Params", "CC", ins.many_parameters, "parameters"),
        )
        out = _heading("Where to look")
        for title, metric_label, second_label, refs, metric in function_lists:
            if refs:
                headers = [metric_label, second_label, "Function", "Location"]
                align = "rlll" if metric == "complexity" else "rrll"
                out += [title, *table(headers, _fn_rows(refs, metric), align), ""]
        if ins.large_files:
            rows = [[str(n), p] for p, n in ins.large_files]
            out += ["Large files (code lines):", *table(["Lines", "File"], rows, "rl"), ""]
        if ins.syntax_error_files:
            out.append("Files with syntax errors (results may be partial):")
            out += [f"  {p}" for p in ins.syntax_error_files] + [""]
        if len(out) == 3:
            out.append("Nothing above the warning thresholds. Nice.")
        return out

    @staticmethod
    def _connections(report: ProjectReport) -> list[str]:
        graph, ins = report.dependencies, report.insights
        internal_edges = sum(len(t) for t in graph.edges.values())
        out = [
            *_heading("How the pieces connect"),
            f"Internal imports: {internal_edges} between {len(report.files)} files",
        ]
        for title, counts in (
            ("Most depended-on files (imported by):", ins.most_imported),
            ("Files with the most internal imports:", ins.most_dependent),
        ):
            if counts:
                rows = [[str(n), p] for p, n in counts]
                out += ["", title, *table(["Count", "File"], rows, "rl")]

        out.append("")
        if graph.cycles:
            out.append(f"Circular dependencies ({len(graph.cycles)}):")
            out += ["  " + " <-> ".join(cycle) for cycle in graph.cycles]
        else:
            out.append("No circular dependencies.")

        third_party = [e for e in graph.external if e.kind == "third_party"]
        if third_party:
            rows = [[e.name, e.language, f"{e.used_by} files"] for e in third_party]
            out += [
                "",
                "Third-party packages:",
                *table(["Package", "Language", "Used by"], rows, "llr"),
            ]
        stdlib = [e.name for e in graph.external if e.kind == "stdlib"]
        if stdlib:
            out += ["", "Standard library: " + ", ".join(stdlib)]
        return out

    @staticmethod
    def _skipped(report: ProjectReport) -> list[str]:
        if not report.skipped:
            return []
        return [*_heading("Skipped files"), *(f"  {s.path}: {s.reason}" for s in report.skipped)]


@register_reporter
class MarkdownReporter(Reporter):
    format_name = "markdown"
    file_extension = ".md"

    def render(self, report: ProjectReport) -> str:
        s = report.summary()
        lines = report.total_lines
        ins = report.insights
        graph = report.dependencies
        md: list[str] = [
            f"# CodeLens report: `{report.root}`",
            "",
            f"_Generated {report.generated_at} by CodeLens {report.codelens_version}_",
            "",
            "## Overview",
            "",
            "| Metric | Value |",
            "|---|---:|",
            f"| Files | {s['files']} |",
            f"| Code lines | {lines.code} |",
            f"| Comment lines | {lines.comment} |",
            f"| Functions | {s['functions']} |",
            f"| Classes | {s['classes']} |",
            f"| Average complexity | {s['average_complexity']} |",
            f"| Documentation coverage | {_pct(s['documentation_coverage'])} |",
            "",
            "## Languages",
            "",
            "| Language | Files | Code | Functions | Classes |",
            "|---|---:|---:|---:|---:|",
        ]
        md += [
            f"| {lang.language} | {lang.files} | {lang.lines.code} "
            f"| {lang.functions} | {lang.classes} |"
            for lang in report.by_language()
        ]

        def fn_table(title: str, refs: list[FunctionRef], metric: str, label: str) -> None:
            if not refs:
                return
            md.extend(
                [
                    "",
                    f"### {title}",
                    "",
                    f"| {label} | Rank | Function | Location |",
                    "|---:|:-:|---|---|",
                ]
            )
            md.extend(
                f"| {getattr(r, metric)} | {r.rank} | `{r.qualified_name}` "
                f"| `{r.path}:{r.start_line}` |"
                for r in refs
            )

        md.extend(["", "## Where to look"])
        fn_table("Most complex functions", ins.complex_functions, "complexity", "Complexity")
        fn_table("Longest functions", ins.long_functions, "length", "Lines")
        fn_table("Many parameters", ins.many_parameters, "parameters", "Params")
        if ins.large_files:
            md.extend(["", "### Large files", "", "| Code lines | File |", "|---:|---|"])
            md.extend(f"| {n} | `{p}` |" for p, n in ins.large_files)

        md.extend(["", "## How the pieces connect", ""])
        if ins.most_imported:
            md.extend(["| Imported by | File |", "|---:|---|"])
            md.extend(f"| {n} | `{p}` |" for p, n in ins.most_imported)
            md.append("")
        if graph.cycles:
            md.append(f"**Circular dependencies ({len(graph.cycles)}):**")
            md.append("")
            md.extend("- " + " ↔ ".join(f"`{p}`" for p in c) for c in graph.cycles)
        else:
            md.append("No circular dependencies.")
        third_party = [e for e in graph.external if e.kind == "third_party"]
        if third_party:
            md.extend(
                [
                    "",
                    "### Third-party packages",
                    "",
                    "| Package | Language | Used by |",
                    "|---|---|---:|",
                ]
            )
            md.extend(f"| `{e.name}` | {e.language} | {e.used_by} |" for e in third_party)
        return "\n".join(md) + "\n"
