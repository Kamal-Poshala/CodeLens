from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar, TypeVar

from codelens.models import ProjectReport


class Reporter(ABC):
    """Renders a ProjectReport into one output format."""

    format_name: ClassVar[str]
    file_extension: ClassVar[str]

    @abstractmethod
    def render(self, report: ProjectReport) -> str: ...


R = TypeVar("R", bound=type[Reporter])
_REPORTERS: dict[str, type[Reporter]] = {}


def register_reporter(cls: R) -> R:
    _REPORTERS[cls.format_name] = cls
    return cls


def get_reporter(format_name: str) -> Reporter:
    try:
        return _REPORTERS[format_name]()
    except KeyError:
        raise ValueError(
            f"Unknown format {format_name!r}; choose from {', '.join(available_formats())}"
        ) from None


def available_formats() -> list[str]:
    return sorted(_REPORTERS)


def table(headers: list[str], rows: list[list[str]], align: str | None = None) -> list[str]:
    """Plain ASCII table. ``align`` is one char per column: 'l' or 'r'."""
    align = align or "l" * len(headers)
    widths = [len(h) for h in headers]
    for row in rows:
        widths = [max(w, len(c)) for w, c in zip(widths, row, strict=True)]

    def fmt(cells: list[str]) -> str:
        parts = [
            c.rjust(w) if a == "r" else c.ljust(w)
            for c, w, a in zip(cells, widths, align, strict=True)
        ]
        return "  ".join(parts).rstrip()

    return [fmt(headers), "  ".join("-" * w for w in widths), *(fmt(r) for r in rows)]
