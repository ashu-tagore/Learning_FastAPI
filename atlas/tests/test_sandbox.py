"""The sandbox against real Docker: code that tries to get out, or to never end (lesson 8.4)."""

import os
import textwrap
from collections.abc import Iterator

import pytest

from atlas.sandbox import LABEL, OUTPUT_CHARS, Sandbox, SandboxError, SandboxResult, as_tar


@pytest.fixture
def sandbox() -> Iterator[Sandbox]:
    """Any image with Python will do: the isolation comes from how it is started."""
    image = os.environ.get("TEST_SANDBOX_IMAGE")
    if image is None:
        pytest.skip("set TEST_SANDBOX_IMAGE to run sandbox tests (see lesson 8.4)")
    sandbox = Sandbox(image, timeout=20)
    # What an interrupted test run left behind is not this test's fault.
    before = set(containers(sandbox))
    yield sandbox
    assert set(containers(sandbox)) <= before


def containers(sandbox: Sandbox) -> list[str]:
    """This image's sandboxes, running or not: other tests may use another one."""
    filters = f'{{"label":["{LABEL}"],"ancestor":["{sandbox.image}"]}}'
    answer = sandbox.docker.get(
        "http://docker/v1.44/containers/json", params={"all": "1", "filters": filters}
    )
    return [container["Id"] for container in answer.json()]


def run(sandbox: Sandbox, script: str) -> SandboxResult:
    files = {"script.py": textwrap.dedent(script)}
    return sandbox.run(None, ["python", "script.py"], files)


def test_a_script_runs_next_to_the_project(sandbox: Sandbox) -> None:
    project = as_tar({"engine.py": "NAME = 'ignite'"})
    script = "import engine, sys; print(engine.NAME); sys.exit('went wrong')"

    result = sandbox.run(project, ["python", "script.py"], {"script.py": script})

    assert (result.exit_code, result.output) == (1, "ignite\nwent wrong\n")
    assert result.stopped_by is None and not result.succeeded


@pytest.mark.parametrize(
    ("attempt", "refused_with"),
    [
        ("socket.create_connection(('1.1.1.1', 443), 3)", "Network is unreachable"),
        ("socket.gethostbyname('github.com')", "name resolution"),
        ("open('/src/engine.py', 'w')", "Permission denied"),
        ("open('/var/tmp/note', 'w')", "Read-only file system"),
        ("os.setuid(0)", "Operation not permitted"),
        ("os.stat('/var/run/docker.sock')", "No such file"),
    ],
)
def test_there_is_no_way_out(sandbox: Sandbox, attempt: str, refused_with: str) -> None:
    result = run(sandbox, f"import os, socket\n{attempt}")

    assert result.exit_code == 1
    assert refused_with in result.output


def test_it_knows_no_secrets(sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "a-secret-of-the-worker")

    result = run(sandbox, "import os; print(dict(os.environ))")

    assert result.succeeded
    assert "a-secret-of-the-worker" not in result.output


def test_a_script_that_never_ends_is_stopped(sandbox: Sandbox) -> None:
    sandbox.timeout = 2
    result = run(sandbox, "print('started')\nwhile True: pass")

    assert result.stopped_by == "time limit (2 seconds)"
    assert (result.output, result.succeeded) == ("started\n", False)


def test_a_script_that_eats_memory_is_stopped(sandbox: Sandbox) -> None:
    result = run(sandbox, "hoard = []\nwhile True: hoard.append(bytearray(50_000_000))")

    assert result.stopped_by == "memory limit (2 GB)"


def test_a_script_cannot_start_endless_processes(sandbox: Sandbox) -> None:
    script = """
        import os, time
        children = 0
        try:
            while children < 1000:
                if os.fork() == 0:
                    time.sleep(10)
                    os._exit(0)
                children += 1
        except OSError as error:
            print(children, error)
        """
    result = run(sandbox, script)

    children, error = result.output.split(maxsplit=1)
    assert int(children) < 128
    assert "Resource temporarily unavailable" in error


def test_endless_output_is_cut_and_keeps_the_end(sandbox: Sandbox) -> None:
    result = run(sandbox, "for n in range(500_000): print('line', n)\nraise ValueError('the end')")

    assert result.output.startswith("[... earlier output left out ...]")
    assert result.output.endswith("ValueError: the end\n")
    assert len(result.output) < OUTPUT_CHARS + 100


def test_nothing_is_left_for_the_next_script(sandbox: Sandbox) -> None:
    run(sandbox, "open('/tmp/note', 'w').write('hello')")
    result = run(sandbox, "import os; print(os.listdir('/tmp'), os.listdir('/src'))")

    assert result.output == "[] ['script.py']\n"


def test_containers_of_a_killed_worker_are_removed(sandbox: Sandbox) -> None:
    created = sandbox._call("POST", "/containers/create", json=sandbox._container(["true"]))
    assert created.json()["Id"] in containers(sandbox)

    assert sandbox.remove_leftovers() == 0  # it may belong to another worker, still at work
    sandbox.timeout = -1
    assert sandbox.remove_leftovers() >= 1
    assert created.json()["Id"] not in containers(sandbox)


def test_without_docker_the_error_says_so() -> None:
    with pytest.raises(SandboxError, match="cannot reach Docker"):
        Sandbox("any", socket="/nonexistent.sock").run(None, ["true"])
