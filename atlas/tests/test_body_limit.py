from collections.abc import AsyncIterator

import httpx
import pytest

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("path", ["/webhooks/github", "/auth/register"])
async def test_a_huge_request_is_not_read_to_its_end(client: httpx.AsyncClient, path: str) -> None:
    pieces_sent = 0

    async def ten_megabytes() -> AsyncIterator[bytes]:
        nonlocal pieces_sent
        for _ in range(100):
            pieces_sent += 1
            yield b"0" * 100_000

    headers = {"X-GitHub-Event": "push", "Content-Type": "application/json"}
    response = await client.post(path, content=ten_megabytes(), headers=headers)

    assert response.status_code == 413
    assert pieces_sent < 20
