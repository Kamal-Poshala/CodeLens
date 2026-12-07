from __future__ import annotations

from pathlib import Path

import pytest

from codelens import sources
from codelens.sources import (
    SourceError,
    prepare_source,
    project_name_for,
    resolve_local_path,
    validate_git_url,
)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/pallets/flask",
        "https://github.com/pallets/flask.git",
        "https://gitlab.com/group/sub/project/",
    ],
)
def test_valid_git_urls(url: str) -> None:
    assert validate_git_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/a/b",  # not https
        "git@github.com:a/b.git",  # ssh
        "https://user:token@github.com/a/b",  # credentials
        "https://github.com/a/../../etc",
        "https://github.com/a/b;rm -rf",
        "file:///etc/passwd",
    ],
)
def test_rejected_git_urls(url: str) -> None:
    with pytest.raises(SourceError):
        validate_git_url(url)


def test_local_paths_must_be_inside_allowed_roots(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    (allowed / "proj").mkdir(parents=True)
    (tmp_path / "secret").mkdir()

    assert (
        resolve_local_path(str(allowed / "proj"), (allowed.resolve(),))
        == (allowed / "proj").resolve()
    )
    with pytest.raises(SourceError, match="outside the allowed roots"):
        resolve_local_path(str(tmp_path / "secret"), (allowed.resolve(),))
    with pytest.raises(SourceError, match="outside the allowed roots"):
        resolve_local_path(str(allowed / ".." / "secret"), (allowed.resolve(),))
    with pytest.raises(SourceError, match="outside the allowed roots"):
        resolve_local_path(str(allowed / "proj"), ())  # no roots configured
    with pytest.raises(SourceError, match="not a directory"):
        resolve_local_path(str(tmp_path / "missing"), None)


def test_git_source_is_cloned_and_cleaned_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_git(args: list[str], cwd: Path | None, timeout: float) -> str:
        calls.append(args)
        if args[0] == "clone":
            checkout = Path(args[-1])
            checkout.mkdir()
            (checkout / "main.py").write_text("x = 1\n", encoding="utf-8")
            return ""
        return "deadbeef"

    monkeypatch.setattr(sources, "_run_git", fake_git)
    with prepare_source("https://github.com/a/b", workspace=tmp_path) as prepared:
        assert (prepared.path / "main.py").exists()
        assert prepared.revision == "deadbeef"
        checkout = prepared.path
    assert not checkout.exists()
    assert calls[0][:3] == ["clone", "--depth", "1"]


def test_git_can_be_disabled() -> None:
    with (
        pytest.raises(SourceError, match="disabled"),
        prepare_source("https://github.com/a/b", allow_git=False),
    ):
        pass


def test_project_names() -> None:
    assert project_name_for("https://github.com/pallets/flask.git") == "pallets/flask"
    assert project_name_for(".") == Path.cwd().name
