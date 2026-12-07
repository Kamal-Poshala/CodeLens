"""Turn a project source (a local folder or a git URL) into a folder on disk.

Git sources are shallow-cloned into a temporary folder that is removed when
the context manager exits. Only ``https://`` URLs without embedded
credentials are accepted, and git is run with prompts and hooks disabled.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_GIT_URL = re.compile(
    r"^https://(?P<host>[A-Za-z0-9.-]+(?::\d+)?)/(?P<path>[A-Za-z0-9._~/-]+?)(?:\.git)?/?$"
)


class SourceError(ValueError):
    """The source cannot be used: invalid, not allowed, or failed to fetch."""


@dataclass(frozen=True)
class PreparedSource:
    path: Path
    revision: str | None  # commit SHA for git sources


def is_git_url(source: str) -> bool:
    return source.startswith(("https://", "http://", "git@", "ssh://", "git://"))


def validate_git_url(url: str) -> str:
    if "@" in url.split("//", 1)[-1].split("/", 1)[0]:
        raise SourceError("git URLs must not contain credentials")
    match = _GIT_URL.match(url)
    if not match or ".." in match.group("path"):
        raise SourceError(
            "only public https:// git URLs are supported, e.g. https://github.com/owner/repo"
        )
    return url


def resolve_local_path(source: str, allowed_roots: tuple[Path, ...] | None) -> Path:
    """Validate a local folder. ``allowed_roots=None`` allows any folder (CLI use)."""
    path = Path(source).expanduser().resolve()
    if not path.is_dir():
        raise SourceError(f"not a directory: {source}")
    if allowed_roots is not None and not any(
        path == root or root in path.parents for root in allowed_roots
    ):
        raise SourceError(
            "path is outside the allowed roots (set CODELENS_ALLOWED_ROOTS or --allow-root)"
        )
    return path


def _run_git(args: list[str], cwd: Path | None, timeout: float) -> str:
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",  # never wait for a password
        "GIT_ASKPASS": "echo",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    try:
        result = subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "protocol.allow=never",
                "-c",
                "protocol.https.allow=always",
                *args,
            ],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise SourceError("git is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise SourceError(f"git timed out after {timeout:.0f}s") from exc
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip().splitlines()
        raise SourceError(f"git failed: {message[-1] if message else 'unknown error'}")
    return result.stdout.strip()


def _force_remove(func: Callable[..., Any], path: str, _exc: object) -> None:
    # git marks pack files read-only, which blocks deletion on Windows
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _remove_tree(path: Path) -> None:
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_force_remove)
    else:  # pragma: no cover - older Pythons
        shutil.rmtree(path, onerror=_force_remove)


@contextmanager
def prepare_source(
    source: str,
    *,
    allowed_roots: tuple[Path, ...] | None = None,
    allow_git: bool = True,
    workspace: Path | None = None,
    clone_timeout: float = 120.0,
) -> Iterator[PreparedSource]:
    if not is_git_url(source):
        yield PreparedSource(resolve_local_path(source, allowed_roots), revision=None)
        return

    if not allow_git:
        raise SourceError("git sources are disabled on this server")
    url = validate_git_url(source)
    if workspace is not None:
        workspace.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="codelens-", dir=workspace))
    try:
        checkout = tmp / "repo"
        _run_git(
            [
                "clone",
                "--depth",
                "1",
                "--single-branch",
                "--no-tags",
                "--quiet",
                url,
                str(checkout),
            ],
            cwd=None,
            timeout=clone_timeout,
        )
        revision = _run_git(["rev-parse", "HEAD"], cwd=checkout, timeout=30)
        yield PreparedSource(checkout, revision=revision)
    finally:
        _remove_tree(tmp)


def project_name_for(source: str) -> str:
    """A readable default project name: the repo or folder name."""
    if is_git_url(source):
        tail = source.rstrip("/").rsplit("/", 2)
        name = "/".join(tail[-2:])
        return name.removesuffix(".git")
    return Path(source).expanduser().resolve().name
