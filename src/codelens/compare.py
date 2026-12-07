"""Compare two analyses of the same project: what got better, what got worse.

Pure functions over ``ProjectReport`` objects, so the CLI (two JSON files) and
the API (two stored analyses) share the exact same logic.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from codelens.models import ProjectReport, complexity_rank


@dataclass
class MetricDelta:
    name: str
    before: float
    after: float

    @property
    def change(self) -> float:
        return round(self.after - self.before, 3)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "change": self.change}


@dataclass
class FunctionChange:
    path: str
    qualified_name: str
    before: int | None  # complexity in the base run; None if the function is new
    after: int | None  # complexity in the head run; None if it was removed

    @property
    def change(self) -> int:
        return (self.after or 0) - (self.before or 0)

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "change": self.change,
            "rank_before": complexity_rank(self.before) if self.before is not None else None,
            "rank_after": complexity_rank(self.after) if self.after is not None else None,
        }


@dataclass
class ReportComparison:
    metrics: list[MetricDelta] = field(default_factory=list)
    added_files: list[str] = field(default_factory=list)
    removed_files: list[str] = field(default_factory=list)
    worsened_functions: list[FunctionChange] = field(default_factory=list)
    improved_functions: list[FunctionChange] = field(default_factory=list)
    new_complex_functions: list[FunctionChange] = field(default_factory=list)
    new_cycles: list[list[str]] = field(default_factory=list)
    resolved_cycles: list[list[str]] = field(default_factory=list)
    added_dependencies: list[str] = field(default_factory=list)
    removed_dependencies: list[str] = field(default_factory=list)

    @property
    def has_regressions(self) -> bool:
        """True if the head run added hotspots, added import cycles, or pushed an
        existing function into a worse complexity rank (B -> C, not 3 -> 4)."""
        rank_drops = any(
            complexity_rank(f.after) != complexity_rank(f.before)
            for f in self.worsened_functions
            if f.before is not None and f.after is not None
        )
        return bool(self.new_complex_functions or self.new_cycles) or rank_drops

    def to_dict(self) -> dict[str, Any]:
        return {
            "has_regressions": self.has_regressions,
            "metrics": [m.to_dict() for m in self.metrics],
            "added_files": self.added_files,
            "removed_files": self.removed_files,
            "worsened_functions": [f.to_dict() for f in self.worsened_functions],
            "improved_functions": [f.to_dict() for f in self.improved_functions],
            "new_complex_functions": [f.to_dict() for f in self.new_complex_functions],
            "new_cycles": self.new_cycles,
            "resolved_cycles": self.resolved_cycles,
            "added_dependencies": self.added_dependencies,
            "removed_dependencies": self.removed_dependencies,
        }


def _function_complexities(report: ProjectReport) -> dict[tuple[str, str], int]:
    # Overloads (Java) share a qualified name; track the worst one.
    result: dict[tuple[str, str], int] = {}
    for f, fn in report.all_functions:
        key = (f.path, fn.qualified_name)
        result[key] = max(result.get(key, 0), fn.complexity)
    return result


def _third_party(report: ProjectReport) -> set[str]:
    return {
        f"{e.language}:{e.name}" for e in report.dependencies.external if e.kind == "third_party"
    }


def compare_reports(
    base: ProjectReport, head: ProjectReport, complexity_threshold: int = 10
) -> ReportComparison:
    before_summary, after_summary = base.summary(), head.summary()
    metrics = [
        MetricDelta("files", before_summary["files"], after_summary["files"]),
        MetricDelta("code_lines", base.total_lines.code, head.total_lines.code),
        MetricDelta("functions", before_summary["functions"], after_summary["functions"]),
        MetricDelta("classes", before_summary["classes"], after_summary["classes"]),
        MetricDelta(
            "average_complexity",
            before_summary["average_complexity"],
            after_summary["average_complexity"],
        ),
        MetricDelta(
            "documentation_coverage",
            before_summary["documentation_coverage"],
            after_summary["documentation_coverage"],
        ),
        MetricDelta(
            "circular_dependencies",
            len(base.dependencies.cycles),
            len(head.dependencies.cycles),
        ),
    ]

    base_files = {f.path for f in base.files}
    head_files = {f.path for f in head.files}

    before_fns = _function_complexities(base)
    after_fns = _function_complexities(head)
    worsened, improved, new_complex = [], [], []
    for key, after in after_fns.items():
        before = before_fns.get(key)
        change = FunctionChange(key[0], key[1], before, after)
        if before is None:
            if after > complexity_threshold:
                new_complex.append(change)
        elif after > before:
            worsened.append(change)
        elif after < before:
            improved.append(change)

    def by_size(changes: list[FunctionChange]) -> list[FunctionChange]:
        return sorted(changes, key=lambda c: (-abs(c.change), c.path, c.qualified_name))

    base_cycles = {tuple(c) for c in base.dependencies.cycles}
    head_cycles = {tuple(c) for c in head.dependencies.cycles}
    base_deps, head_deps = _third_party(base), _third_party(head)

    return ReportComparison(
        metrics=metrics,
        added_files=sorted(head_files - base_files),
        removed_files=sorted(base_files - head_files),
        worsened_functions=by_size(worsened),
        improved_functions=by_size(improved),
        new_complex_functions=sorted(new_complex, key=lambda c: -(c.after or 0)),
        new_cycles=[list(c) for c in sorted(head_cycles - base_cycles)],
        resolved_cycles=[list(c) for c in sorted(base_cycles - head_cycles)],
        added_dependencies=sorted(head_deps - base_deps),
        removed_dependencies=sorted(base_deps - head_deps),
    )


def render_comparison(comparison: ReportComparison, limit: int = 10) -> str:
    """Plain-text rendering for the terminal."""
    out = ["CodeLens comparison", "==================="]
    for m in comparison.metrics:
        sign = "+" if m.change > 0 else ""
        out.append(f"{m.name:<24} {m.before:>10g} -> {m.after:<10g} ({sign}{m.change:g})")

    def fn_lines(title: str, changes: list[FunctionChange]) -> None:
        if changes:
            out.extend(["", f"{title} ({len(changes)}):"])
            out.extend(
                f"  {c.before if c.before is not None else '-':>3} -> {c.after:<3} "
                f"{c.qualified_name}  {c.path}"
                for c in changes[:limit]
            )

    fn_lines("New complex functions", comparison.new_complex_functions)
    fn_lines("More complex", comparison.worsened_functions)
    fn_lines("Simpler", comparison.improved_functions)
    for title, items in (
        ("Added files", comparison.added_files),
        ("Removed files", comparison.removed_files),
        ("New third-party dependencies", comparison.added_dependencies),
        ("Dropped third-party dependencies", comparison.removed_dependencies),
    ):
        if items:
            out.extend(["", f"{title} ({len(items)}):", *(f"  {i}" for i in items[:limit])])
    for title, cycles in (
        ("New circular dependencies", comparison.new_cycles),
        ("Resolved circular dependencies", comparison.resolved_cycles),
    ):
        if cycles:
            out.extend(["", f"{title}:", *("  " + " <-> ".join(c) for c in cycles)])
    out.extend(["", "Regressions found." if comparison.has_regressions else "No regressions."])
    return "\n".join(out) + "\n"
