"""Checks a deployed Atlas from outside, as a visitor sees it (lesson 7.14).

The tests run Atlas without the platform around it. What the platform adds, HTTPS, a proxy,
settings typed into a form, can only be checked on the real site.
"""

import httpx

# One more than /auth/login allows from one address in a minute (routes/auth.py).
LOGINS = 21
# Anyone can send these with any value. A limit that believes them limits nobody.
ADDRESS_HEADERS = ("X-Forwarded-For", "X-Real-IP", "CF-Connecting-IP", "True-Client-IP")
# 429: counted correctly. 403: the platform refused the invented header itself.
REFUSED = {403, 429}


async def check_site(url: str, transport: httpx.AsyncBaseTransport | None = None) -> list[str]:
    """What is wrong with the site at this address, in words; an empty list means nothing."""
    # A free host may need a minute to wake up.
    async with httpx.AsyncClient(base_url=url, timeout=90, transport=transport) as visitor:
        try:
            ready = await visitor.get("/ready")
        except httpx.TransportError as error:
            return [f"no answer from {url}: {error}"]
        if ready.status_code != 200:
            return [f"/ready answers {ready.status_code}: is DATABASE_URL right?"]

        problems = []
        if visitor.base_url.scheme != "https":
            problems.append("not HTTPS: passwords would travel readable")
        if (await visitor.get("/app/")).status_code != 200:
            problems.append("no web interface at /app/: is WEB_DIR set?")
        if (await visitor.get("/metrics")).status_code != 404:
            problems.append("everyone can read /metrics: set SERVE_METRICS=false")
        for header in ADDRESS_HEADERS:
            if await gets_around_the_limit(visitor, header):
                problems.append(
                    f"an invented {header} gets around the login limit, or Redis is down"
                )
        return problems


async def gets_around_the_limit(visitor: httpx.AsyncClient, header: str) -> bool:
    status_code = 0
    for attempt in range(LOGINS):
        # From 203.0.113.0/24, which is reserved for examples: nobody's real address.
        invented = {header: f"203.0.113.{attempt}"}
        # An empty form: it counts as a login, and costs the server no password hashing.
        response = await visitor.post("/auth/login", headers=invented)
        status_code = response.status_code
    return status_code not in REFUSED
