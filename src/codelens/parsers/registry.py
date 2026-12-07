"""Factory-based parser registry.

Parser classes register themselves with the ``@registry.register`` decorator.
The registry is then the only place that knows which class handles which
language or file extension: callers ask for a parser by path or by language
name and get back a ready instance. Adding a language never edits this file
or any existing parser.
"""

from __future__ import annotations

from pathlib import PurePath
from typing import TypeVar

from codelens.parsers.base import LanguageParser, ParserUnavailableError

P = TypeVar("P", bound=type[LanguageParser])


class ParserRegistry:
    def __init__(self) -> None:
        self._classes: dict[str, type[LanguageParser]] = {}
        self._by_extension: dict[str, str] = {}
        self._instances: dict[str, LanguageParser] = {}

    # ---- registration -------------------------------------------------
    def register(self, parser_cls: P) -> P:
        """Class decorator: make a parser available under its name and extensions."""
        name = parser_cls.name
        if name in self._classes:
            raise ValueError(f"A parser for {name!r} is already registered")
        for ext in parser_cls.extensions:
            ext = ext.lower()
            if ext in self._by_extension:
                raise ValueError(
                    f"Extension {ext!r} is already handled by {self._by_extension[ext]!r}"
                )
        self._classes[name] = parser_cls
        for ext in parser_cls.extensions:
            self._by_extension[ext.lower()] = name
        return parser_cls

    # ---- lookup ---------------------------------------------------------
    @property
    def languages(self) -> list[str]:
        return sorted(self._classes)

    def extensions_for(self, language: str) -> tuple[str, ...]:
        return self._classes[language].extensions

    def language_for(self, path: str | PurePath) -> str | None:
        return self._by_extension.get(PurePath(path).suffix.lower())

    # ---- factory --------------------------------------------------------
    def create(self, language: str) -> LanguageParser:
        """Return the parser for ``language``, building it on first use.

        Parsers hold a compiled tree-sitter grammar, so one instance per
        language is created and reused.
        """
        if language not in self._classes:
            raise KeyError(f"No parser registered for {language!r}")
        if language not in self._instances:
            self._instances[language] = self._classes[language]()
        return self._instances[language]

    def for_path(self, path: str | PurePath) -> LanguageParser | None:
        language = self.language_for(path)
        return self.create(language) if language else None

    def is_available(self, language: str) -> bool:
        try:
            self.create(language)
        except ParserUnavailableError:
            return False
        return True


#: The default registry; built-in parsers register themselves here on import.
registry = ParserRegistry()
