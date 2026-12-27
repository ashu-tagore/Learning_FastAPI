"""Running code nobody has read, in a container made for that one run (lesson 8.4).

    sandbox = Sandbox("atlas-sandbox-ignite:local")
    source = snapshots.download("pytorch/ignite", commit)
    result = sandbox.run(source, ["python", "script.py"], files={"script.py": "print(1)"})
    print(result.exit_code, result.output)

The code was written by a model that had read text written by strangers, so it is treated
as if a stranger had written it. It gets the project's files and a processor for a while:
no network, no secrets, no way to become root, no disk that outlives it.

Talks to Docker's HTTP API over its socket, so the image needs no docker command. Whoever
may use that socket is root on the machine: only the agent worker gets it.
"""

import io
import logging
import tarfile
import time
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger("atlas.sandbox")

DOCKER_SOCKET = "/var/run/docker.sock"
# The oldest API that current Docker versions still accept; every field below exists in it.
API = "http://docker/v1.44"
LABEL = "atlas.sandbox"
# The project's files are put here. A volume, so that it exists only as long as the container;
# the files belong to root, so the code can read but not change them.
SOURCE_DIR = "/src"

MEMORY_BYTES = 2 * 1024**3  # PyTorch alone needs a few hundred megabytes
CPUS = 2
PROCESSES = 128
TIMEOUT_SECONDS = 120
# Docker keeps this much of what the code prints; a loop that prints forever fills no disk.
LOG_LIMIT = "1m"
# The end is kept: that is where Python puts the error.
OUTPUT_CHARS = 4_000


class SandboxError(Exception):
    """The sandbox itself failed (no Docker, no image). Says nothing about the code."""


@dataclass(frozen=True)
class SandboxResult:
    exit_code: int
    output: str
    seconds: float
    # Why the sandbox ended it, if it did.
    stopped_by: str | None = None

    @property
    def succeeded(self) -> bool:
        return self.exit_code == 0 and self.stopped_by is None


class Sandbox:
    def __init__(
        self,
        image: str,
        timeout: float = TIMEOUT_SECONDS,
        socket: str = DOCKER_SOCKET,
    ) -> None:
        self.image = image
        self.timeout = timeout
        self.docker = httpx.Client(transport=httpx.HTTPTransport(uds=socket), timeout=60)

    def run(
        self, source: bytes | None, command: list[str], files: dict[str, str] | None = None
    ) -> SandboxResult:
        """Run a command in a fresh copy of the project (a .tar.gz), with some files added."""
        created = self._call("POST", "/containers/create", json=self._container(command))
        container = f"/containers/{created.json()['Id']}"
        try:
            if source is not None:
                self._put_files(container, source)
            if files:
                self._put_files(container, as_tar(files))
            return self._run_to_the_end(container)
        finally:
            # Also when the code still runs, and with everything it wrote (v=1: its volume).
            self._call("DELETE", container, params={"force": "1", "v": "1"})

    def _container(self, command: list[str]) -> dict[str, Any]:
        return {
            "Image": self.image,
            "Cmd": command,
            "WorkingDir": SOURCE_DIR,
            "User": "1000:1000",
            # One terminal for output and errors. As two streams, Docker mixes up their order,
            # and the error, which matters most, can end up before the text that is cut off.
            "Tty": True,
            "Env": ["NO_COLOR=1", "TERM=dumb"],
            "Labels": {LABEL: "1"},
            "HostConfig": {
                "NetworkMode": "none",
                "Memory": MEMORY_BYTES,
                # Memory and swap together: the same number means no swap.
                "MemorySwap": MEMORY_BYTES,
                "NanoCpus": CPUS * 10**9,
                "PidsLimit": PROCESSES,
                "ReadonlyRootfs": True,
                "Tmpfs": {"/tmp": "size=256m,mode=1777"},
                "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges"],
                "Mounts": [{"Type": "volume", "Target": SOURCE_DIR}],
                "LogConfig": {
                    "Type": "json-file",
                    "Config": {"max-size": LOG_LIMIT, "max-file": "1"},
                },
            },
        }

    def _put_files(self, container: str, archive: bytes) -> None:
        self._call("PUT", f"{container}/archive", params={"path": SOURCE_DIR}, content=archive)

    def _run_to_the_end(self, container: str) -> SandboxResult:
        started = time.monotonic()
        stopped_by = None
        self._call("POST", f"{container}/start")
        try:
            self._call("POST", f"{container}/wait", timeout=self.timeout)
        except httpx.ReadTimeout:
            stopped_by = f"time limit ({self.timeout:.0f} seconds)"
            self._call("POST", f"{container}/kill", expected=(204, 409))  # 409: just ended
        seconds = round(time.monotonic() - started, 1)

        state = self._call("GET", f"{container}/json").json()["State"]
        if state["OOMKilled"]:
            stopped_by = f"memory limit ({MEMORY_BYTES // 1024**3} GB)"
        logs = self._call("GET", f"{container}/logs", params={"stdout": "1", "stderr": "1"})
        # A terminal ends its lines with two characters.
        output = logs.content.decode(errors="replace").replace("\r\n", "\n")
        if len(output) > OUTPUT_CHARS:
            output = "[... earlier output left out ...]\n" + output[-OUTPUT_CHARS:]
        return SandboxResult(state["ExitCode"], output, seconds, stopped_by)

    def _call(
        self, method: str, path: str, expected: tuple[int, ...] = (200, 201, 204), **options: Any
    ) -> httpx.Response:
        try:
            response = self.docker.request(method, API + path, **options)
        except httpx.ReadTimeout:
            raise
        except httpx.TransportError as error:
            raise SandboxError(f"cannot reach Docker: {error}") from error
        if response.status_code not in expected:
            raise SandboxError(f"Docker refused {method} {path}: {response.text[:200]}")
        return response

    def remove_leftovers(self) -> int:
        """Remove containers of a worker that was killed before it could; returns how many."""
        found = self._call(
            "GET", "/containers/json", params={"all": "1", "filters": f'{{"label":["{LABEL}"]}}'}
        )
        # Another worker's container is younger than this, or it would have been stopped.
        too_old = time.time() - 2 * self.timeout
        leftovers = [c["Id"] for c in found.json() if c["Created"] < too_old]
        for container_id in leftovers:
            self._call(
                "DELETE",
                f"/containers/{container_id}",
                params={"force": "1", "v": "1"},
                expected=(204, 404),
            )
        return len(leftovers)


def as_tar(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, text in files.items():
            data = text.encode()
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            entry.mode = 0o644
            archive.addfile(entry, io.BytesIO(data))
    return buffer.getvalue()
