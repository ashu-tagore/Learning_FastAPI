"""Atlas behind a hosting platform's proxy, and the check that finds what's wrong there (7.14)."""

import os
import re
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from starlette.types import ASGIApp, Receive, Scope, Send
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from atlas.api.app import create_app
from atlas.config import ApiSettings
from atlas.site_check import check_site

pytestmark = pytest.mark.anyio

WEB = Path(__file__).parents[2] / "web"
needs_redis = pytest.mark.skipif("TEST_REDIS_URL" not in os.environ, reason="needs TEST_REDIS_URL")


class PlatformProxy:
    """What the hosting platform puts in front: every request reaches Atlas from one address.

    It names the visitor in CF-Connecting-IP, replacing what they sent there, and adds them to
    the end of X-Forwarded-For, keeping what they sent there. Those are Cloudflare's rules.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.visitor = "198.51.100.7"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            sent = dict(scope["headers"])
            sent[b"cf-connecting-ip"] = self.visitor.encode()
            chain = [sent.get(b"x-forwarded-for"), self.visitor.encode()]
            sent[b"x-forwarded-for"] = b", ".join(part for part in chain if part)
            scope = {**scope, "headers": list(sent.items()), "client": ("10.0.0.1", 40000)}
        await self.app(scope, receive, send)


@pytest.fixture
def public_settings(api_settings: ApiSettings) -> ApiSettings:
    """The settings of the public site, on top of the usual ones for tests."""
    changes = {
        "serve_metrics": False,
        "web_dir": str(WEB),
        "client_address_header": "CF-Connecting-IP",
    }
    return api_settings.model_copy(update=changes)


def deployed(settings: ApiSettings, api_app: FastAPI) -> PlatformProxy:
    """Atlas with these settings behind the proxy, on the test's database and Redis."""
    app = create_app(settings)
    app.dependency_overrides = api_app.dependency_overrides
    return PlatformProxy(app)


async def check(app: ASGIApp, url: str = "https://atlas.test") -> list[str]:
    return await check_site(url, transport=httpx.ASGITransport(app=app))


@needs_redis
async def test_a_site_set_up_correctly_has_no_problems(
    public_settings: ApiSettings, api_app: FastAPI
) -> None:
    assert await check(deployed(public_settings, api_app)) == []


@needs_redis
async def test_visitors_dont_use_up_each_others_logins(
    public_settings: ApiSettings, api_app: FastAPI
) -> None:
    proxy = deployed(public_settings, api_app)
    transport = httpx.ASGITransport(app=proxy)
    async with httpx.AsyncClient(transport=transport, base_url="https://atlas.test") as client:
        for _ in range(21):
            mine = await client.post("/auth/login")
        proxy.visitor = "198.51.100.8"
        someone_elses = await client.post("/auth/login")

    assert mine.status_code == 429
    assert someone_elses.status_code == 422  # an empty form, but not refused


@needs_redis
async def test_believing_a_header_visitors_can_write_is_found(
    public_settings: ApiSettings, api_app: FastAPI
) -> None:
    public_settings.client_address_header = "X-Forwarded-For"

    [problem] = await check(deployed(public_settings, api_app))

    assert "X-Forwarded-For gets around the login limit" in problem


@needs_redis
async def test_without_the_setting_nobody_gets_around_the_limit(
    public_settings: ApiSettings, api_app: FastAPI
) -> None:
    """Everybody shares one limit then: a nuisance, not a hole."""
    public_settings.client_address_header = None

    assert await check(deployed(public_settings, api_app)) == []


@needs_redis
async def test_a_proxy_that_does_not_name_the_visitor_opens_no_hole(
    public_settings: ApiSettings, api_app: FastAPI
) -> None:
    """With FORWARDED_ALLOW_IPS=*, uvicorn takes the address from a header visitors write."""
    public_settings.client_address_header = "X-Never-Sent"
    site = deployed(public_settings, api_app)
    site.app = ProxyHeadersMiddleware(site.app, trusted_hosts="*")  # type: ignore[arg-type, assignment]

    assert await check(site) == []


@needs_redis
async def test_forgotten_settings_are_named(api_settings: ApiSettings, api_app: FastAPI) -> None:
    problems = await check(deployed(api_settings, api_app), url="http://atlas.test")

    assert [problem.split(":")[0] for problem in problems] == [
        "not HTTPS",
        "no web interface at /app/",
        "everyone can read /metrics",
    ]


async def test_a_site_that_doesnt_answer_is_a_problem_not_a_crash() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused")

    problems = await check_site("https://atlas.test", transport=httpx.MockTransport(refuse))

    assert problems == ["no answer from https://atlas.test: Connection refused"]


def test_the_settings_for_the_public_host_exist() -> None:
    """A misspelt setting is ignored in silence, and /metrics would stay public."""
    named = set(re.findall(r"- key: (\w+)", (WEB.parent / "render.yaml").read_text()))
    read_by_others = {"FORWARDED_ALLOW_IPS", "PORT"}  # Uvicorn, and Render itself

    assert {name.lower() for name in named - read_by_others} <= set(ApiSettings.model_fields)
