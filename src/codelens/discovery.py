"""Find the source files in a project that CodeLens should analyze."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path

from codelens.config import AnalysisConfig
from codelens.parsers.registry import ParserRegistry


@dataclass(frozen=True)
class _GitIgnoreRule:
    regex: re.Pattern[str]
    negated: bool
    dir_only: bool


def _glob_to_regex(pattern: str) -> str:
    out, i = [], 0
    while i < len(pattern):
        ch = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        if ch == "*":
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        elif ch == "[":
            end = pattern.find("]", i)
            if end == -1:
                out.append(re.escape(ch))
            else:
                out.append(pattern[i : end + 1])
                i = end
        else:
            out.append(re.escape(ch))
        i += 1
    return "".join(out)


class GitIgnore:
    """A small, dependency-free subset of .gitignore matching.

    Supports comments, negation, directory-only patterns, anchored patterns
    and ``**``. Only the project's top-level .gitignore is read.
    """

    def __init__(self, lines: list[str]) -> None:
        self.rules: list[_GitIgnoreRule] = []
        for raw in lines:
            line = raw.rstrip("\n").rstrip()
            if not line or line.startswith("#"):
                continue
            negated = line.startswith("!")
            if negated:
                line = line[1:]
            dir_only = line.endswith("/")
            line = line.strip("/") if dir_only else line
            anchored = "/" in line.lstrip("/") or line.startswith("/")
            body = _glob_to_regex(line.lstrip("/"))
            prefix = "" if anchored else "(?:.*/)?"
            self.rules.append(_GitIgnoreRule(re.compile(f"^{prefix}{body}$"), negated, dir_only))

    @classmethod
    def load(cls, root: Path) -> GitIgnore:
        path = root / ".gitignore"
        if not path.is_file():
            return cls([])
        return cls(path.read_text(encoding="utf-8", errors="replace").splitlines())

    def ignores(self, rel_path: str, is_dir: bool) -> bool:
        ignored = False
        for rule in self.rules:
            if rule.dir_only and not is_dir:
                continue
            if rule.regex.match(rel_path):
                ignored = not rule.negated
        return ignored


def discover_files(
    root: Path, registry: ParserRegistry, config: AnalysisConfig
) -> Iterator[tuple[Path, str]]:
    """Yield ``(absolute_path, language)`` for every analyzable file, in stable order."""
    root = root.resolve()
    gitignore = GitIgnore.load(root) if config.respect_gitignore else GitIgnore([])

    def excluded(rel: str, is_dir: bool) -> bool:
        if gitignore.ignores(rel, is_dir):
            return True
        return any(
            fnmatch(rel, pat) or fnmatch(rel.rsplit("/", 1)[-1], pat) for pat in config.exclude
        )

    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        rel_dir = current.relative_to(root).as_posix()
        rel_prefix = "" if rel_dir == "." else rel_dir + "/"

        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in config.ignored_dirs
            and (config.include_hidden or not d.startswith("."))
            and not excluded(rel_prefix + d, is_dir=True)
        )
        for name in sorted(filenames):
            if not config.include_hidden and name.startswith("."):
                continue
            language = registry.language_for(name)
            if language is None:
                continue
            if config.languages is not None and language not in config.languages:
                continue
            if excluded(rel_prefix + name, is_dir=False):
                continue
            yield current / name, language
