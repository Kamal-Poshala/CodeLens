from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


def _flag(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _execution(value: str) -> Literal["inline", "queue"]:
    value = value.strip().lower()
    if value not in ("inline", "queue"):
        raise ValueError(f"CODELENS_EXECUTION must be 'inline' or 'queue', not {value!r}")
    return value  # type: ignore[return-value]


@dataclass(frozen=True)
class Settings:
    """Server configuration, read from ``CODELENS_*`` environment variables."""

    database_url: str = "sqlite:///codelens.db"
    #: local folders the API may analyze; empty = local paths disabled
    allowed_roots: tuple[Path, ...] = ()
    allow_git: bool = True
    #: where git sources are cloned (system temp folder if unset)
    workspace: Path | None = None
    clone_timeout: float = 120.0
    max_snippet_bytes: int = 200_000
    #: "inline": the API process runs analyses itself (simple, single process).
    #: "queue": the API only enqueues; `codelens worker` processes run them.
    execution: Literal["inline", "queue"] = "inline"
    lease_seconds: float = 300.0
    max_attempts: int = 3
    poll_interval: float = 2.0
    #: run database migrations when the API starts
    auto_migrate: bool = True

    @classmethod
    def from_env(cls) -> Settings:
        env = os.environ
        roots = tuple(
            Path(p).expanduser().resolve()
            for p in env.get("CODELENS_ALLOWED_ROOTS", "").split(os.pathsep)
            if p.strip()
        )
        workspace = env.get("CODELENS_WORKSPACE")
        return cls(
            database_url=env.get("CODELENS_DATABASE_URL", cls.database_url),
            allowed_roots=roots,
            allow_git=_flag(env.get("CODELENS_ALLOW_GIT"), default=True),
            workspace=Path(workspace) if workspace else None,
            clone_timeout=float(env.get("CODELENS_CLONE_TIMEOUT", cls.clone_timeout)),
            execution=_execution(env.get("CODELENS_EXECUTION", cls.execution)),
            lease_seconds=float(env.get("CODELENS_LEASE_SECONDS", cls.lease_seconds)),
            max_attempts=int(env.get("CODELENS_MAX_ATTEMPTS", cls.max_attempts)),
            poll_interval=float(env.get("CODELENS_POLL_INTERVAL", cls.poll_interval)),
            auto_migrate=_flag(env.get("CODELENS_AUTO_MIGRATE"), default=True),
        )
