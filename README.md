# CodeLens

[![CI](https://github.com/Kamal-Poshala/CodeLens/actions/workflows/ci.yml/badge.svg)](https://github.com/Kamal-Poshala/CodeLens/actions/workflows/ci.yml)

CodeLens reads a codebase and tells you useful things about it:

- **What it contains**: files, languages, lines of code, functions, classes, documentation coverage.
- **Where the risky parts are**: the most complex, longest and widest functions, oversized files, files that fail to parse.
- **How the pieces connect**: an internal dependency graph, the most depended-on files, circular dependencies, and every third-party and standard-library package in use.

It parses real syntax trees with [tree-sitter](https://tree-sitter.github.io/), so the same analysis works across **Python, JavaScript and Java**, and new languages plug in as a single class. Use it as a CLI, or run it as a REST service that stores every analysis and shows how a codebase changes over time.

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

## Run the whole platform with Docker

```bash
docker compose up --build
```

This starts PostgreSQL, runs the database migrations, and starts the API plus two workers. Open http://localhost:8000/docs. The current folder is mounted read-only at `/projects`, so `{"source": "/projects"}` analyzes this repository. Point `CODELENS_PROJECTS` at another folder to analyze something else, and use `docker compose up --scale worker=4` for more workers.

```
            +------------------+   enqueue (INSERT)    +------------+
 client --> |  API  (FastAPI)  | --------------------> | PostgreSQL |
            +------------------+                       |  analyses  |
                                  claim / renew lease  |  (queue)   |
            +------------------+ <-------------------> |  reports   |
            | worker  x N      |   save results        +------------+
            | clone + analyze  |
            +------------------+
```

## Install

Requires Python 3.10+.

```bash
python -m venv .venv
.venv/Scripts/activate          # Windows;  source .venv/bin/activate on macOS/Linux
pip install -e ".[dev]"         # everything; use ".[server]" for the API only, "." for the CLI only
```

## Usage

```bash
codelens analyze path/to/project                 # readable report in the terminal
codelens analyze https://github.com/pallets/flask # any public git repo (shallow clone, then deleted)
codelens analyze . -f json -o report.json        # machine-readable, full detail
codelens analyze . -f markdown -o REPORT.md      # for PRs and wikis
codelens analyze . -l python -x "tests/*"        # one language, skip tests
codelens analyze . --fail-over 15                # exit 1 if any function's complexity > 15 (CI gate)
codelens languages                               # supported languages and extensions
codelens compare old.json new.json               # what got better or worse between two reports
codelens compare old.json new.json --fail-on-regression   # exit 1 on new hotspots or import cycles
```

`.gitignore` is respected by default, and dependency folders (`node_modules`, `.venv`, `build`, `target`, ...) are always skipped.

## REST API

```bash
codelens serve --allow-root ~/code          # http://127.0.0.1:8000, interactive docs at /docs
```

```bash
# register a project (a public git URL, or a folder under an allowed root)
curl -X POST localhost:8000/projects -H "content-type: application/json" \
     -d '{"source": "https://github.com/pallets/flask"}'
# start an analysis: returns 202 immediately, runs in the background
curl -X POST localhost:8000/projects/1/analyses
# poll until status is "completed"
curl localhost:8000/analyses/1
# ask questions with SQL-backed filters
curl "localhost:8000/analyses/1/functions?min_complexity=15&path_prefix=src/flask/"
```

| Endpoint | Purpose |
|---|---|
| `POST /projects`, `GET /projects`, `GET/DELETE /projects/{id}` | Register and manage projects |
| `POST /projects/{id}/analyses` | Start an analysis (202 + background job) |
| `GET /projects/{id}/analyses` | Analysis history, newest first |
| `GET /projects/{id}/trend` | Headline metrics across completed analyses, for charts |
| `GET /analyses/{id}` | Status, timing, analyzed commit SHA, summary |
| `GET /analyses/{id}/report?format=json\|markdown\|text` | The full report |
| `GET /analyses/{id}/functions` | Functions filtered by complexity, language, path; sorted, paginated |
| `GET /analyses/{id}/files` | Files sorted by size, complexity or fan-in |
| `GET /analyses/{id}/dependencies` | Import graph, external packages, cycles |
| `GET /analyses/{id}/compare?base={id}` | What changed since an earlier analysis |
| `POST /snippets/analyze` | Analyze one file sent in the body, synchronously |

`codelens serve` runs analyses inside the API process, which is all you need on one machine. For a deployment, run `codelens serve --queue` and as many `codelens worker` processes as you like. They share nothing but the database.

```bash
codelens db upgrade        # apply schema migrations (also done automatically on startup)
codelens serve --queue     # API only enqueues
codelens worker            # claims and runs analyses; Ctrl+C finishes the current one first
codelens worker --once     # drain the queue and exit (handy for cron or CI)
```

`GET /health` is the liveness check. `GET /health/ready` returns 503 until the database is reachable and fully migrated.

Configuration comes from environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `CODELENS_DATABASE_URL` | `sqlite:///codelens.db` | Any SQLAlchemy URL, e.g. `postgresql+psycopg://...` |
| `CODELENS_ALLOWED_ROOTS` | *(empty)* | Folders the API may read (`os.pathsep`-separated). Empty means local paths are refused. |
| `CODELENS_ALLOW_GIT` | `true` | Allow `https://` git sources |
| `CODELENS_WORKSPACE` | system temp | Where git sources are cloned |
| `CODELENS_CLONE_TIMEOUT` | `120` | Seconds before a clone is abandoned |
| `CODELENS_EXECUTION` | `inline` | `inline` (API runs analyses) or `queue` (workers do) |
| `CODELENS_LEASE_SECONDS` | `300` | How long a worker's claim lasts without renewal |
| `CODELENS_MAX_ATTEMPTS` | `3` | Claims before an analysis whose workers keep dying is failed |
| `CODELENS_POLL_INTERVAL` | `2` | Seconds an idle worker waits between polls |
| `CODELENS_AUTO_MIGRATE` | `true` | Apply migrations on startup (compose turns this off and uses a migration job) |
| `CODELENS_LOG_LEVEL` | `INFO` | Log level for `serve` and `worker` |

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
                      REST API (FastAPI)        Worker (codelens worker)
                      routes ----------> AnalysisService <--------'
                                         |    (claim, lease, run)
                                         |                 Repository (ABC)
            CLI (argparse)               |                       |
                 \                       |                 SqlRepository + Alembic
                  \                      |              (SQLAlchemy: SQLite/Postgres)
                  v                      v
       prepare_source (folder | git clone) -> ProjectAnalyzer.analyze(root, config) -> ProjectReport
                                                                    compare_reports(base, head)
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
  compare.py          diff two reports: metric deltas, worse/better functions, new cycles
  sources.py          local folder validation and safe shallow git clones
  cli.py              thin argparse layer
  worker.py           queue worker: poll, claim, run, graceful shutdown on SIGTERM
  storage/
    repository.py     Repository interface + domain records (Project, AnalysisRecord)
    sql.py            SQLAlchemy models, SqlRepository, atomic claims and leases
    migrate.py        run Alembic migrations from code
  migrations/         Alembic environment and versioned schema migrations
  api/
    app.py            create_app() factory: wiring, lifespan, error-to-status mapping
    routes.py         HTTP endpoints only; no business rules
    service.py        AnalysisService: the use cases (validate, run, record failures)
    schemas.py        Pydantic request/response models (the /docs contract)
    settings.py       CODELENS_* environment configuration
```

### Design decisions

**tree-sitter instead of Python's `ast`.** `ast` only parses Python. tree-sitter gives a concrete syntax tree for dozens of languages through one API, keeps going on files with syntax errors (they are flagged, not fatal), and exposes exact positions for every token.

**A factory-based parser registry.** Each language is one `LanguageParser` subclass that registers itself with `@registry.register`. The registry maps extensions to classes and builds one cached instance per language on demand. Nothing outside the parser knows which languages exist, so adding one never edits existing code (open/closed principle).

**Template method in the base parser.** The tree walk, complexity counting, line classification and docstring detection live in `LanguageParser`. A subclass mostly declares *facts* (`function_types`, `decision_types`, ...) and overrides a few hooks where its grammar differs. Java's `switch_label` rule and JavaScript's "an arrow function only counts if it is named" rule are each a few lines.

**Dependency resolution belongs to each language.** Python resolves `from ..core import x` against package directories, JavaScript resolves `./lib` to `lib/index.js`, Java expands `import com.acme.*` to every class in the package. The graph builder only asks each parser for the names a file can be imported by (`module_keys`) and the names an import could mean (`import_candidates`), then matches them. Ambiguous matches are dropped instead of guessed.

**Layers from the start.** The analyzer returns plain data (`ProjectReport`) and never prints; reporters never analyze; the CLI only wires the two together. Every model serializes to and from dicts, so stage 2 can store reports in a database and serve them over HTTP without touching the core.

**Repository pattern for storage.** The API depends on the `Repository` interface, never on SQLAlchemy. `SqlRepository` runs on SQLite for development and PostgreSQL in production by changing one URL; tests run against in-memory SQLite.

**Each analysis is stored twice, on purpose.** The full report is kept as JSON so any report can be rebuilt exactly. Every file and function is also a row with indexes, so "functions over complexity 20 under `src/api/`" is a SQL query, not a scan through a large JSON document. Headline numbers are copied onto the analysis row so history and trend queries never touch the big columns.

**Long work happens off the request.** Starting an analysis returns `202 Accepted` with an ID to poll. Failures are recorded on the analysis, with the reason, instead of crashing the worker.

**The job queue is the database.** Pending analyses are rows, so there is no Redis or broker to run.
- *Claiming is a compare-and-set.* A worker claims a job with `UPDATE ... WHERE id = ? AND status = 'pending'`. That single statement is atomic on SQLite and PostgreSQL, so two workers can never both win; a test races six threads over thirty jobs to prove it.
- *A claim is a lease.* A heartbeat thread renews it while the worker runs. If the worker crashes or is killed, the lease expires and another worker reclaims the job.
- *Retries are capped.* After `CODELENS_MAX_ATTEMPTS` claims the job is failed with an explanation, so a repo that crashes every worker can't loop forever.
- *Stale workers can't overwrite.* A worker that lost its lease gets `LeaseLostError` when it tries to save, so a late result never replaces the current one.
- *Shutdown is graceful.* `SIGTERM` lets the current analysis finish.

**Versioned schema.** Alembic migrations ship inside the package, so an installed CodeLens can migrate its own database with `codelens db upgrade`. A test checks that applying the migrations builds exactly the schema the models declare, so a model change without a migration fails CI. Another test upgrades a Stage 2 database in place.

**Container image.** The build is multi-stage: wheels are built first, and the runtime image has no compilers, runs as a non-root user and includes a health check. In compose, a one-shot `migrate` service owns schema changes, and the API and workers wait for it to finish.

**Untrusted input is fenced in.** The API reads local folders only under configured roots (`..` tricks are resolved first), and git sources must be credential-free `https://` URLs. Git runs with prompts disabled, only the https protocol allowed, a timeout, and a shallow clone that is always deleted afterwards.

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
pytest --cov=codelens     # 100 tests, ~95% coverage (in-memory SQLite)
# the storage, API, queue and migration tests can also run on PostgreSQL:
CODELENS_TEST_DATABASE_URL=postgresql+psycopg://user:pass@localhost/test pytest tests/test_queue.py
ruff check src tests && ruff format --check src tests
mypy src                  # strict mode
```

### Continuous integration

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every push and pull request:

| Job | What it checks |
|---|---|
| Lint and type-check | `ruff format`, `ruff check`, `mypy --strict` |
| Tests | Python 3.10–3.13 on Linux, plus Windows |
| Tests on PostgreSQL | storage, API, queue and migration tests against a real Postgres service |
| CodeLens on itself | fails if any function's complexity exceeds 20; on pull requests, compares against the base branch and fails on new hotspots or import cycles; posts the report to the job summary |
| Docker | builds the image, starts the full compose stack, runs [`scripts/smoke_test.py`](scripts/smoke_test.py) through the API |
| Publish | on `v*` tags only, pushes the image to GitHub Container Registry |

## Roadmap

1. **CLI analyzer** - done: multi-language parsing, metrics, dependency graph, text/JSON/Markdown reports, CI gate.
2. **REST service + database** - done: FastAPI service, SQLAlchemy storage, background analyses of folders or git URLs, queryable functions/files, history, trends and run-to-run comparison.
3. **Containerized platform + CI/CD** - done: Docker image, docker-compose with PostgreSQL, database-backed job queue with leases and retries, Alembic migrations, and a CI pipeline (multi-version tests, Postgres tests, end-to-end container test, CodeLens gating its own complexity).
4. **RAG / LLM layer** - index functions and classes, retrieve the relevant code for a question, and have a language model answer from the actual source.

## Known limitations

- Java classes in the same package can use each other without an import; those edges are not detected yet.
- JavaScript resolution covers relative imports; path aliases (`@/components`) and TypeScript are not handled yet.
- Idle workers poll the database every few seconds. That is plenty for analysis jobs, but a very busy system would use PostgreSQL `LISTEN/NOTIFY` or a broker instead.
- The API has no authentication yet. Run it on a private network, or behind a proxy that authenticates.
- Python imports are resolved against every suffix of a file's path, so two modules with the same name reached by a short import are reported as unresolved rather than guessed.
