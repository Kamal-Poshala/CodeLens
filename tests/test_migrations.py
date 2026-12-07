from __future__ import annotations

from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import inspect

from codelens.api.app import create_app
from codelens.api.settings import Settings
from codelens.cli import EXIT_OK, main
from codelens.storage import migrate
from codelens.storage.sql import Base, SqlRepository, create_db_engine


def test_migrations_build_exactly_the_model_schema(db_url: str) -> None:
    """If a model changes without a migration, this test fails."""
    repo = SqlRepository.from_url(db_url)
    with repo.engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        diff = compare_metadata(context, Base.metadata)
    repo.close()
    assert diff == []


def test_upgrade_is_idempotent_and_reports_head(db_url: str) -> None:
    repo = SqlRepository.from_url(db_url)
    repo.migrate()  # second run is a no-op
    assert migrate.current_revision(repo.engine) == migrate.head_revision()
    assert repo.schema_is_current()
    repo.close()


def test_downgrade_and_upgrade_round_trip(db_url: str) -> None:
    repo = SqlRepository.from_url(db_url)
    project = repo.create_project("keep-me", "/x", "path")
    migrate.downgrade(repo.engine, "0001")
    columns = {c["name"] for c in inspect(repo.engine).get_columns("analyses")}
    assert "lease_expires_at" not in columns
    migrate.upgrade(repo.engine)
    assert repo.get_project(project.id) is not None  # data survives
    repo.close()


def test_stage2_database_upgrades_in_place(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'old.db'}"
    engine = create_db_engine(url)
    migrate.upgrade(engine, "0001")  # what a stage-2 install had
    engine.dispose()

    repo = SqlRepository.from_url(url)  # starting the new version migrates
    project = repo.create_project("p", "/x", "path")
    analysis = repo.create_analysis(project.id)
    assert analysis.attempts == 0
    repo.close()


def test_readiness_reports_pending_migrations(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'ready.db'}"
    engine = create_db_engine(url)
    migrate.upgrade(engine, "0001")
    engine.dispose()

    settings = Settings(database_url=url, auto_migrate=False)
    with TestClient(create_app(settings)) as client:
        not_ready = client.get("/health/ready")
        assert not_ready.status_code == 503
        assert not_ready.json()["checks"] == {"database": True, "migrations": False}

    main(["db", "upgrade", "--db", url])
    with TestClient(create_app(settings)) as client:
        assert client.get("/health/ready").status_code == 200


def test_db_cli(tmp_path: Path, capsys: object) -> None:
    url = f"sqlite:///{tmp_path / 'cli.db'}"
    assert main(["db", "upgrade", "--db", url]) == EXIT_OK
    assert main(["db", "current", "--db", url]) == EXIT_OK
    assert main(["db", "downgrade", "0001", "--db", url]) == EXIT_OK
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "database revision: 0002 (up to date)" in out
    assert "database revision: 0001 (head is 0002)" in out
