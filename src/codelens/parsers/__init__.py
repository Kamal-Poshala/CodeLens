"""Language parsers.

Importing this package registers the built-in parsers with the default
registry. To add a language, create a module with a ``LanguageParser``
subclass decorated with ``@registry.register`` and import it here.
"""

from codelens.parsers import java_parser, javascript_parser, python_parser  # noqa: F401
from codelens.parsers.base import LanguageParser, ParserUnavailableError
from codelens.parsers.registry import ParserRegistry, registry

__all__ = ["LanguageParser", "ParserRegistry", "ParserUnavailableError", "registry"]
