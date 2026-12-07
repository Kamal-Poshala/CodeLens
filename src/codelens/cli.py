"""Command-line interface: a thin layer over ProjectAnalyzer and the reporters."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from codelens import __version__
from codelens.analyzer import ProjectAnalyzer
from codelens.config import AnalysisConfig
from codelens.parsers import registry
from codelens.reporting import available_formats, get_reporter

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
        "path", nargs="?", default=".", help="project root (default: current folder)"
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
    return parser


def _cmd_analyze(args: argparse.Namespace) -> int:
    root = Path(args.path)
    if not root.is_dir():
        print(f"codelens: not a directory: {root}", file=sys.stderr)
        return EXIT_USAGE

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

    report = ProjectAnalyzer(config).analyze(root, on_file=progress if show_progress else None)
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


def _cmd_languages() -> int:
    for language in registry.languages:
        status = "ok" if registry.is_available(language) else "grammar not installed"
        exts = " ".join(registry.extensions_for(language))
        print(f"{language:<12} {exts:<24} {status}")
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    # Never crash on consoles that cannot encode a character in a path or name.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(errors="replace")

    args = _build_parser().parse_args(argv)
    if args.command == "analyze":
        return _cmd_analyze(args)
    return _cmd_languages()


if __name__ == "__main__":
    raise SystemExit(main())
