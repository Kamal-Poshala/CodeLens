# CodeLens

CodeLens reads a codebase and tells you useful things about it:

- **What it contains**: files, languages, lines of code, functions, classes, documentation coverage.
- **Where the risky parts are**: the most complex, longest and widest functions, oversized files, files that fail to parse.
- **How the pieces connect**: an internal dependency graph, the most depended-on files, circular dependencies, and every third-party and standard-library package in use.

It parses real syntax trees with [tree-sitter](https://tree-sitter.github.io/), so the same analysis works across **Python, JavaScript and Java**, and new languages plug in as a single class.

```text
$ codelens analyze ./pip
Overview
========
Files analyzed:   403
Lines:            130615 total, 108070 code, 6583 comment, 18209 blank
Functions:        5278 (average complexity 3.13)
Classes:          909
Documented:       47% of functions and classes

Where to look
=============
Most complex functions (cyclomatic complexity):
CC  Rank  Function            Location
--  ----  ------------------  -----------------------------------
49  F     Style.__init__      _vendor/rich/style.py:122
49  F     Table._render       _vendor/rich/table.py:747
47  F     get_scheme          _internal/locations/__init__.py:214
...
Circular dependencies (5):
  _internal/resolution/resolvelib/candidates.py <-> _internal/resolution/resolvelib/factory.py
...
```

## Install

Requires Python 3.10+.

```bash
python -m venv .venv
.venv/Scripts/activate          # Windows;  source .venv/bin/activate on macOS/Linux
pip install -e ".[dev]"
```

## Usage

```bash
codelens analyze path/to/project                 # readable report in the terminal
codelens analyze . -f json -o report.json        # machine-readable, full detail
codelens analyze . -f markdown -o REPORT.md      # for PRs and wikis
codelens analyze . -l python -x "tests/*"        # one language, skip tests
codelens analyze . --fail-over 15                # exit 1 if any function's complexity > 15 (CI gate)
codelens languages                               # supported languages and extensions
```

`.gitignore` is respected by default, and dependency folders (`node_modules`, `.venv`, `build`, `target`, ...) are always skipped.

## What the metrics mean

| Metric | Definition |
|---|---|
| **Cyclomatic complexity (CC)** | 1 + the number of decision points in a function: `if`/`elif`, loops, `catch`/`except`, ternaries, `case` labels, and short-circuit `and`/`or`/`&&`/`||`/`??`. Nested functions are measured separately. |
| **Rank** | A 1-5, B 6-10, C 11-20, D 21-30, E 31-40, F 41+ (the bands used by radon). Functions above B are flagged by default. |
| **Code / comment / blank lines** | Taken from the syntax tree, not by regex: a line is code if any non-comment token touches it, so multi-line strings count as code. |
| **Documented** | Python docstrings; `/** ... */` doc comments for JavaScript and Java. |
| **Imported by / imports** | Fan-in and fan-out in the internal dependency graph. High fan-in files are where a change ripples furthest. |
| **Circular dependencies** | Strongly connected components of the import graph (Tarjan's algorithm). |

## Architecture

```
            CLI (argparse)            REST API (stage 2)
                 \                        /
                  v                      v
               ProjectAnalyzer.analyze(root, config)  -> ProjectReport
                  |            |             |
          discover_files   ParserRegistry   build_dependency_graph
           (.gitignore)    (factory)        (resolution + cycles)
                               |
               LanguageParser (template, tree-sitter)
              /                |                 \
        PythonParser    JavaScriptParser     JavaParser
```

```
src/codelens/
  models.py           language-neutral dataclasses; to_dict/from_dict on everything
  config.py           AnalysisConfig: filters and thresholds shared by every interface
  discovery.py        walks the tree, applies .gitignore and excludes
  analyzer.py         ProjectAnalyzer: the single entry point; computes insights
  graph.py            resolves imports to files, classifies externals, finds cycles
  parsers/
    base.py           LanguageParser: tree walk, metrics, line counting
    registry.py       ParserRegistry: the factory
    python_parser.py  javascript_parser.py  java_parser.py
  reporting/          Reporter interface + text, JSON and Markdown renderers
  cli.py              thin argparse layer
```

### Design decisions

**tree-sitter instead of Python's `ast`.** `ast` only parses Python. tree-sitter gives a concrete syntax tree for dozens of languages through one API, keeps going on files with syntax errors (they are flagged, not fatal), and exposes exact positions for every token.

**A factory-based parser registry.** Each language is one `LanguageParser` subclass that registers itself with `@registry.register`. The registry maps extensions to classes and builds one cached instance per language on demand. Nothing outside the parser knows which languages exist, so adding one never edits existing code (open/closed principle).

**Template method in the base parser.** The tree walk, complexity counting, line classification and docstring detection live in `LanguageParser`. A subclass mostly declares *facts* (`function_types`, `decision_types`, ...) and overrides a few hooks where its grammar differs. Java's `switch_label` rule and JavaScript's "an arrow function only counts if it is named" rule are each a few lines.

**Dependency resolution belongs to each language.** Python resolves `from ..core import x` against package directories, JavaScript resolves `./lib` to `lib/index.js`, Java expands `import com.acme.*` to every class in the package. The graph builder only asks each parser for the names a file can be imported by (`module_keys`) and the names an import could mean (`import_candidates`), then matches them. Ambiguous matches are dropped instead of guessed.

**Layers from the start.** The analyzer returns plain data (`ProjectReport`) and never prints; reporters never analyze; the CLI only wires the two together. Every model serializes to and from dicts, so stage 2 can store reports in a database and serve them over HTTP without touching the core.

**No recursion on syntax trees.** Every tree walk and the cycle finder use explicit stacks, so deeply nested generated code cannot hit Python's recursion limit (there's a test with a 5,000-file import chain).

### Adding a language

```python
# src/codelens/parsers/go_parser.py
@registry.register
class GoParser(LanguageParser):
    name = "go"
    extensions = (".go",)
    function_types = frozenset({"function_declaration", "method_declaration"})
    class_types = frozenset({"type_declaration"})
    decision_types = frozenset({"if_statement", "for_statement", "expression_case"})

    @classmethod
    def load_grammar(cls):
        import tree_sitter_go
        return tree_sitter_go.language()

    def extract_imports(self, root): ...
    def module_keys(self, analysis, project_name=""): ...
    def import_candidates(self, imp, analysis): ...
    def external_name(self, imp): ...
```

Then import the module in `parsers/__init__.py` and add `tree-sitter-go` to the dependencies.

## Development

```bash
pytest --cov=codelens     # 51 tests, ~94% coverage
ruff check src tests && ruff format --check src tests
mypy src                  # strict mode
```

## Roadmap

1. **CLI analyzer** - done: multi-language parsing, metrics, dependency graph, text/JSON/Markdown reports, CI gate.
2. **REST service + database** - expose `ProjectAnalyzer` over HTTP, persist reports, compare runs over time.
3. **Containerized platform + CI/CD** - Docker image, automated test/lint/build pipeline, CodeLens gating its own complexity.
4. **RAG / LLM layer** - index functions and classes, retrieve the relevant code for a question, and have a language model answer from the actual source.

## Known limitations

- Java classes in the same package can use each other without an import; those edges are not detected yet.
- JavaScript resolution covers relative imports; path aliases (`@/components`) and TypeScript are not handled yet.
- Python imports are resolved against every suffix of a file's path, so two modules with the same name reached by a short import are reported as unresolved rather than guessed.
