"""FastAPI application factory.

``create_app()`` wires settings, storage and the service together. Tests and
other deployments pass their own ``Settings`` or ``Repository``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from codelens import __version__
from codelens.api.routes import router
from codelens.api.service import AnalysisService, ConflictError
from codelens.api.settings import Settings
from codelens.sources import SourceError
from codelens.storage import DuplicateProjectError, NotFoundError, Repository
from codelens.storage.sql import SqlRepository

log = logging.getLogger("codelens.api")


def create_app(settings: Settings | None = None, repository: Repository | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    owns_repo = repository is None
    repo = repository or SqlRepository.from_url(
        settings.database_url, migrate=settings.auto_migrate
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not repo.schema_is_current():
            # Start anyway so /health/ready can say why we are not ready.
            log.warning("database schema is out of date: run `codelens db upgrade`")
        elif settings.execution == "inline":
            # In-process work does not survive a restart; don't leave it "running"
            # forever. (In queue mode workers own that work and recover it themselves.)
            interrupted = repo.fail_unfinished("interrupted: the server restarted")
            if interrupted:
                log.warning("marked %d unfinished analyses as failed", interrupted)
        yield
        if owns_repo:
            repo.close()

    app = FastAPI(
        title="CodeLens",
        version=__version__,
        description=(
            "Reads a codebase and reports what it contains, where the risky parts are, "
            "and how the pieces connect."
        ),
        lifespan=lifespan,
    )
    app.state.service = AnalysisService(repo, settings)
    app.include_router(router)

    # Domain errors -> HTTP status codes, in one place.
    def handler(status: int):  # type: ignore[no-untyped-def]
        async def _handle(_request: Request, exc: Exception) -> JSONResponse:
            return JSONResponse(status_code=status, content={"detail": str(exc)})

        return _handle

    app.add_exception_handler(NotFoundError, handler(404))
    app.add_exception_handler(DuplicateProjectError, handler(409))
    app.add_exception_handler(ConflictError, handler(409))
    app.add_exception_handler(SourceError, handler(422))
    return app
