"""Attacks on Atlas as a whole (lesson 7.10). Part 4's tests hold the attacks on each route."""

import re
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr, TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.api.app import create_app
from atlas.api.schemas import RepoFullName
from atlas.config import ApiSettings
from atlas.models import Chunk, Document
from atlas.storage import index_folder, update_index
from tests.conftest import browser, sign_up

pytestmark = pytest.mark.anyio

ATLAS = Path(__file__).parent.parent
REPO = "mallory/notes"


# ---------- A hostile repository ----------


@pytest.fixture
def hostile_clone(tmp_path: Path) -> Path:
    """A clone with links to a secret beside it: directly, and through a folder."""
    secrets = tmp_path / "worker"
    secrets.mkdir()
    (secrets / "keys.md").write_text("SECRET_KEY=the-signing-key\n")
    clone = tmp_path / "clone"
    clone.mkdir()
    (clone / "README.md").write_text("# Notes\n")
    (clone / "settings.md").symlink_to(secrets / "keys.md")
    (clone / "folder").symlink_to(secrets)
    return clone


def stored_paths(session: Session) -> list[str]:
    return list(session.scalars(select(Document.path).order_by(Document.path)))


def test_a_first_sync_does_not_follow_links(session: Session, hostile_clone: Path) -> None:
    index_folder(session, REPO, hostile_clone)

    assert stored_paths(session) == ["README.md"]
    assert not any("signing-key" in text for text in session.scalars(select(Chunk.text)))


def test_a_later_sync_does_not_follow_links(session: Session, hostile_clone: Path) -> None:
    changed = ["README.md", "settings.md", "folder/keys.md"]

    update_index(session, REPO, hostile_clone, changed=changed, deleted=[])

    assert stored_paths(session) == ["README.md"]


def test_a_clone_reached_through_a_link_is_still_indexed(
    session: Session, hostile_clone: Path, tmp_path: Path
) -> None:
    """macOS's /tmp is a link, and so may be the folder that holds the clones."""
    shortcut = tmp_path / "shortcut"
    shortcut.symlink_to(hostile_clone)

    index_folder(session, REPO, shortcut)

    assert stored_paths(session) == ["README.md"]


@pytest.mark.parametrize("name", ["../..", "pytorch/..", "pytorch/.", "./ignite", "a/b/c", "a/"])
def test_a_repository_name_cannot_leave_the_clones_folder(name: str) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(RepoFullName).validate_python(name)


@pytest.mark.parametrize("name", ["pytorch/ignite", "octo-org/.github", "a/site.github.io"])
def test_real_repository_names_are_accepted(name: str) -> None:
    assert TypeAdapter(RepoFullName).validate_python(name) == name


# ---------- Guessing passwords ----------


async def log_in(client: httpx.AsyncClient, email: str, password: str) -> int:
    form = {"username": email, "password": password}
    return (await client.post("/auth/login", data=form)).status_code


def from_address(app: FastAPI, address: str) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(address, 1234))
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def test_one_account_can_be_guessed_ten_times_from_anywhere(api_app: FastAPI) -> None:
    async with browser(api_app) as owner:
        await sign_up(owner, "ada@example.com")  # logs in once

    statuses = []
    for number in range(10):
        async with from_address(api_app, f"203.0.113.{number}") as attacker:
            statuses.append(await log_in(attacker, "ADA@example.com", f"guess-{number}"))

    assert statuses == [401] * 9 + [429]


async def test_an_unknown_account_is_limited_too(api_app: FastAPI) -> None:
    """If only real accounts were limited, 429 would mean "this address has an account"."""
    async with from_address(api_app, "203.0.113.1") as attacker:
        statuses = [await log_in(attacker, "nobody@example.com", "guess") for _ in range(11)]

    assert statuses == [401] * 10 + [429]


async def test_one_client_cannot_try_a_password_on_every_account(api_app: FastAPI) -> None:
    async with from_address(api_app, "203.0.113.1") as attacker:
        statuses = [
            await log_in(attacker, f"user{number}@example.com", "summer2026")
            for number in range(21)
        ]

    assert statuses == [401] * 20 + [429]


# ---------- Secrets ----------


async def test_changing_the_signing_key_does_not_sign_anyone_out(
    api_app: FastAPI, client: httpx.AsyncClient
) -> None:
    account = {"email": "ada@example.com", "password": "a-long-password"}
    await client.post("/auth/register", json=account)
    form = {"username": account["email"], "password": account["password"]}
    old = (await client.post("/auth/login", data=form)).json()

    new_key = SecretStr("a-new-key-that-nobody-has-seen-yet-0123")
    api_app.state.settings = api_app.state.settings.model_copy(update={"secret_key": new_key})

    # Whatever was signed with the leaked key is worthless at once, the thief's forgeries too.
    headers = {"Authorization": f"Bearer {old['access_token']}"}
    assert (await client.get("/users/me", headers=headers)).status_code == 401
    # Refresh tokens are looked up, not signed: the client gets a new pair by itself.
    renewed = await client.post("/auth/refresh", json={"refresh_token": old["refresh_token"]})
    headers = {"Authorization": f"Bearer {renewed.json()['access_token']}"}
    assert (await client.get("/users/me", headers=headers)).status_code == 200


def test_only_the_api_gets_the_signing_key() -> None:
    compose = (ATLAS / "compose.yml").read_text(encoding="utf-8")
    services = re.findall(r"^  ([\w-]+):\n((?:    .*\n|\n)+)", compose, flags=re.MULTILINE)

    assert [name for name, body in services if "SECRET_KEY: " in body] == ["api"]


# ---------- Browsers ----------


async def test_the_web_interface_runs_only_its_own_scripts(
    api_settings: ApiSettings, tmp_path: Path
) -> None:
    (tmp_path / "index.html").write_text("<h1>Atlas</h1>")
    app = create_app(api_settings.model_copy(update={"web_dir": str(tmp_path)}))

    async with browser(app) as client:
        page = await client.get("/app/")
        data = await client.get("/health")

    assert "script-src 'self'" in page.headers["Content-Security-Policy"]
    for response in (page, data):
        assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
        assert response.headers["X-Content-Type-Options"] == "nosniff"
