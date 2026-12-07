from __future__ import annotations

from dataclasses import dataclass, field

DEFAULT_IGNORED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".idea",
        ".vscode",
        "build",
        "dist",
        "target",
        "out",
        "coverage",
        "site-packages",
        ".gradle",
        ".next",
    }
)


@dataclass(frozen=True)
class AnalysisConfig:
    """Everything that tunes an analysis run. Shared by the CLI and (later) the API."""

    languages: frozenset[str] | None = None  # None = every registered language
    exclude: tuple[str, ...] = ()  # extra glob patterns, matched against relative paths
    ignored_dirs: frozenset[str] = field(default=DEFAULT_IGNORED_DIRS)
    respect_gitignore: bool = True
    include_hidden: bool = False
    max_file_bytes: int = 1_000_000

    # thresholds for insights
    complexity_threshold: int = 10  # flag functions above rank B
    function_length_threshold: int = 50
    parameter_threshold: int = 5
    file_lines_threshold: int = 500
    top_n: int = 10
