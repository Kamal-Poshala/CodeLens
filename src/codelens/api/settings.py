from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _flag(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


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
        )
