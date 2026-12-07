"""Command-line interface: a thin layer over ProjectAnalyzer and the reporters."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from codelens import __version__
from codelens.analyzer import ProjectAnalyzer
from codelens.compare import compare_reports, render_comparison
from codelens.config import AnalysisConfig
from codelens.models import ProjectReport
from codelens.parsers import registry
from codelens.reporting import available_formats, get_reporter
from codelens.sources import SourceError, is_git_url, prepare_source

EXIT_OK = 0
EXIT_THRESHOLD_EXCEEDED = 1
EXIT_USAGE = 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codelens",
        description="Read a codebase and report its structure, risky parts and dependencies.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    analyze = sub.add_parser("analyze", help="analyze a project folder")
    analyze.add_argument(
        "path",
        nargs="?",
        default=".",
        help="project folder or public https git URL (default: current folder)",
    )
    analyze.add_argument(
        "-f", "--format", default="text", choices=available_formats(), help="output format"
    )
    analyze.add_argument("-o", "--output", type=Path, help="write the report to a file")
    analyze.add_argument(
        "-l",
        "--language",
        action="append",
        choices=registry.languages,
        help="only analyze these languages (repeatable)",
    )
    analyze.add_argument(
        "-x",
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="skip paths matching this glob (repeatable)",
    )
    analyze.add_argument("--no-gitignore", action="store_true", help="do not read .gitignore")
    analyze.add_argument("--top", type=int, default=10, help="rows per insight list (default 10)")
    analyze.add_argument(
        "--complexity-threshold",
        type=int,
        default=10,
        help="flag functions with complexity above this (default 10)",
    )
    analyze.add_argument(
        "--fail-over",
        type=int,
        metavar="N",
        help="exit with status 1 if any function's complexity exceeds N (for CI)",
    )
    analyze.add_argument("-q", "--quiet", action="store_true", help="no progress output")

    sub.add_parser("languages", help="list supported languages")

    compare = sub.add_parser("compare", help="compare two JSON reports of the same project")
    compare.add_argument("base", type=Path, help="older report (from `analyze -f json`)")
    compare.add_argument("head", type=Path, help="newer report")
    compare.add_argument("-f", "--format", default="text", choices=["text", "json"])
    compare.add_argument("--complexity-threshold", type=int, default=10)
    compare.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="exit with status 1 if the newer report adds hotspots or import cycles",
    )

    serve = sub.add_parser("serve", help="run the REST API (needs the [server] extra)")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--reload", action="store_true", help="restart on code changes (dev)")
    serve.add_argument(
        "--allow-root",
        action="append",
        default=[],
        type=Path,
        metavar="DIR",
        help="let the API analyze local folders under DIR (repeatable)",
    )
    serve.add_argument("--db", metavar="URL", help="database URL (default sqlite:///codelens.db)")
    serve.add_argument(
        "--queue",
        action="store_true",
        help="only enqueue analyses; run `codelens worker` processes to execute them",
    )

    worker = sub.add_parser("worker", help="process queued analyses (needs the [server] extra)")
    worker.add_argument("--db", metavar="URL", help="database URL (default sqlite:///codelens.db)")
    worker.add_argument("--once", action="store_true", help="drain the queue, then exit")

    db = sub.add_parser("db", help="manage the database schema (migrations)")
    db.add_argument("action", choices=["upgrade", "current", "downgrade"])
    db.add_argument("revision", nargs="?", help="target revision (default: head for upgrade)")
    db.add_argument("--db", metavar="URL", help="database URL (default sqlite:///codelens.db)")
    return parser


def _configure_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("CODELENS_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )


def _server_extra_missing() -> bool:
    try:
        import fastapi  # noqa: F401
        import sqlalchemy  # noqa: F401
    except ImportError:
        print('codelens: install the server extra: pip install "codelens[server]"', file=sys.stderr)
        return True
    return False


def _cmd_analyze(args: argparse.Namespace) -> int:
    config = AnalysisConfig(
        languages=frozenset(args.language) if args.language else None,
        exclude=tuple(args.exclude),
        respect_gitignore=not args.no_gitignore,
        complexity_threshold=args.complexity_threshold,
        top_n=args.top,
    )
    show_progress = not args.quiet and sys.stderr.isatty()
    count = 0

    def progress(rel: str) -> None:
        nonlocal count
        count += 1
        print(f"\r  analyzing {count} files...", end="", file=sys.stderr, flush=True)

    try:
        if is_git_url(args.path) and show_progress:
            print(f"  cloning {args.path}...", file=sys.stderr, flush=True)
        with prepare_source(args.path) as source:
            report = ProjectAnalyzer(config).analyze(
                source.path, on_file=progress if show_progress else None
            )
    except SourceError as exc:
        print(f"codelens: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if is_git_url(args.path):
        report.root = args.path  # not the temporary checkout
    if show_progress:
        print("\r" + " " * 40 + "\r", end="", file=sys.stderr, flush=True)

    rendered = get_reporter(args.format).render(report)
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
        if not args.quiet:
            print(f"Report written to {args.output}", file=sys.stderr)
    else:
        sys.stdout.write(rendered)

    if args.fail_over is not None:
        offenders = [(f, fn) for f, fn in report.all_functions if fn.complexity > args.fail_over]
        if offenders:
            print(
                f"codelens: {len(offenders)} function(s) exceed complexity {args.fail_over}",
                file=sys.stderr,
            )
            for f, fn in sorted(offenders, key=lambda x: -x[1].complexity)[:20]:
                print(
                    f"  {fn.complexity:>3}  {fn.qualified_name}  {f.path}:{fn.start_line}",
                    file=sys.stderr,
                )
            return EXIT_THRESHOLD_EXCEEDED
    return EXIT_OK


def _cmd_languages(_args: argparse.Namespace) -> int:
    for language in registry.languages:
        status = "ok" if registry.is_available(language) else "grammar not installed"
        exts = " ".join(registry.extensions_for(language))
        print(f"{language:<12} {exts:<24} {status}")
    return EXIT_OK


def _load_report(path: Path) -> ProjectReport:
    return ProjectReport.from_dict(json.loads(path.read_text(encoding="utf-8")))


def _cmd_compare(args: argparse.Namespace) -> int:
    try:
        base, head = _load_report(args.base), _load_report(args.head)
    except (OSError, ValueError, KeyError) as exc:
        print(f"codelens: cannot read report: {exc}", file=sys.stderr)
        return EXIT_USAGE
    comparison = compare_reports(base, head, args.complexity_threshold)
    if args.format == "json":
        sys.stdout.write(json.dumps(comparison.to_dict(), indent=2) + "\n")
    else:
        sys.stdout.write(render_comparison(comparison))
    if args.fail_on_regression and comparison.has_regressions:
        return EXIT_THRESHOLD_EXCEEDED
    return EXIT_OK


def _cmd_serve(args: argparse.Namespace) -> int:  # pragma: no cover - starts a server
    try:
        import uvicorn
    except ImportError:
        print('codelens: install the server extra: pip install "codelens[server]"', file=sys.stderr)
        return EXIT_USAGE
    # The app factory reads its settings from the environment (also under --reload).
    if args.allow_root:
        roots = [str(p.resolve()) for p in args.allow_root]
        os.environ["CODELENS_ALLOWED_ROOTS"] = os.pathsep.join(roots)
    if args.db:
        os.environ["CODELENS_DATABASE_URL"] = args.db
    if args.queue:
        os.environ["CODELENS_EXECUTION"] = "queue"
    _configure_logging()
    uvicorn.run(
        "codelens.api.app:create_app",
        factory=True,
        host=args.host,
        port=args.port,
        reload=args.reload,
    )
    return EXIT_OK


def _cmd_worker(args: argparse.Namespace) -> int:  # pragma: no cover - long-running
    if _server_extra_missing():
        return EXIT_USAGE
    from codelens.worker import run_worker

    if args.db:
        os.environ["CODELENS_DATABASE_URL"] = args.db
    _configure_logging()
    return run_worker(once=args.once)


def _cmd_db(args: argparse.Namespace) -> int:
    if _server_extra_missing():
        return EXIT_USAGE
    from codelens.api.settings import Settings
    from codelens.storage import migrate
    from codelens.storage.sql import create_db_engine

    url = args.db or Settings.from_env().database_url
    engine = create_db_engine(url)
    try:
        if args.action == "upgrade":
            migrate.upgrade(engine, args.revision or "head")
        elif args.action == "downgrade":
            if not args.revision:
                print("codelens: downgrade needs a target revision", file=sys.stderr)
                return EXIT_USAGE
            migrate.downgrade(engine, args.revision)
        current = migrate.current_revision(engine)
        head = migrate.head_revision()
        state = "up to date" if current == head else f"head is {head}"
        print(f"database revision: {current or 'empty'} ({state})")
    finally:
        engine.dispose()
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    # Never crash on consoles that cannot encode a character in a path or name.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(errors="replace")

    args = _build_parser().parse_args(argv)
    commands: dict[str, Callable[[argparse.Namespace], int]] = {
        "analyze": _cmd_analyze,
        "compare": _cmd_compare,
        "serve": _cmd_serve,
        "worker": _cmd_worker,
        "db": _cmd_db,
        "languages": _cmd_languages,
    }
    return commands[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
