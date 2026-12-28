"""Trying things out: running a script or the project's tests in a sandbox (lesson 8.6).

The model writes a script that should fail the way the issue says. Whether it does is
decided here, by running it and applying fixed rules: a model that says "I reproduced it" may
have crashed its own script, or written `raise` itself.
"""

import ast
import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from atlas.agent.toolbox import ToolError
from atlas.sandbox import Sandbox, SandboxResult

SCRIPT = "reproduce.py"
# How an answer starts that says yes. Only this file writes it, never a script or a model.
REPRODUCED = "This FAILS AS DESCRIBED."
# Mistakes in the script itself, unless they happen inside the project's own code.
OWN_MISTAKES = (
    "SyntaxError",
    "IndentationError",
    "NameError",
    "ImportError",
    "ModuleNotFoundError",
    "FileNotFoundError",
)


class RunScript(BaseModel):
    """Run a short Python script next to the project's code, to reproduce the issue. The
    script must use the project itself and end with the error the issue describes. If the
    issue is about a wrong value, compare it with an assert that has a message. There is no
    network and no GPU. Each script starts from nothing."""

    model_config = ConfigDict(extra="forbid")

    script: str = Field(min_length=1, max_length=8_000, description="The whole Python script")
    expected_error: str = Field(
        min_length=5,
        max_length=300,
        description="Text from the error that proves the issue, for example "
        "TypeError: unsupported operand",
    )


class RunTests(BaseModel):
    """Run one file of the project's own tests, or one test in it."""

    model_config = ConfigDict(extra="forbid")

    # Never an option: pytest has some that load or run other files.
    path: str = Field(
        pattern=r"^tests/[\w/-]+\.py(::[\w\[\]-]+)*$",
        max_length=300,
        description="For example tests/ignite/metrics/test_accuracy.py::test_compute",
    )


@dataclass(frozen=True)
class Verdict:
    fails_as_described: bool
    reason: str
    result: SandboxResult | None = None


@dataclass(frozen=True)
class Workbench:
    sandbox: Sandbox
    # The project's files, as a .tar.gz.
    source: bytes
    # The name its code is imported by.
    package: str
    runs_left: int

    def run_script(self, wanted: RunScript) -> str:
        self._use_one_run()
        verdict = self.check(wanted.script, wanted.expected_error)
        if verdict.fails_as_described:
            # A failure that comes and goes would send a person after a ghost.
            again = self.check(wanted.script, wanted.expected_error)
            if not again.fails_as_described:
                verdict = Verdict(False, f"The second time it didn't: {again.reason}", again.result)
        answer = REPRODUCED if verdict.fails_as_described else "NOT reproduced."
        answer += f" {verdict.reason}"
        if verdict.result is not None:
            answer += f"\nExit code {verdict.result.exit_code}, output:\n{verdict.result.output}"
            if not verdict.fails_as_described:
                # At the end, because the end is what a small model listens to most.
                next_step = advice(
                    wanted.script, verdict.result, wanted.expected_error, self.package
                )
                answer += f"\nNext: {next_step}"
        return answer

    def run_tests(self, wanted: RunTests) -> str:
        self._use_one_run()
        result = self.sandbox.run(
            self.source,
            ["python", "-m", "pytest", "-q", "--color=no", "-p", "no:cacheprovider", wanted.path],
        )
        ended = result.stopped_by or f"exit code {result.exit_code}"
        return f"pytest {wanted.path}: {ended}, {result.seconds} s\n{result.output}"

    def check(self, script: str, expected_error: str) -> Verdict:
        """Run a script in a fresh sandbox and judge whether it shows the issue."""
        problem = problem_with(script, self.package)
        if problem is not None:
            return Verdict(False, problem)
        result = self.sandbox.run(self.source, ["python", SCRIPT], {SCRIPT: script})
        problem = problem_with_result(result, expected_error, self.package)
        if problem is not None:
            return Verdict(False, problem, result)
        return Verdict(True, "It ends with the expected error.", result)

    def _use_one_run(self) -> None:
        if self.runs_left <= 0:
            raise ToolError("No sandbox runs are left. Finish with what you know.")


def package_of(repo: str) -> str:
    """The name a project's code is imported by: "pytorch/ignite" is ignite, "a/my-tool" my_tool."""
    return repo.split("/")[1].replace("-", "_")


def problem_with(script: str, package: str) -> str | None:
    """What is wrong with a script before it runs: does it use the project, honestly?"""
    try:
        nodes = list(ast.walk(ast.parse(script)))
    except (SyntaxError, ValueError) as error:
        return f"The script is not valid Python: {error}"

    imported: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    uses_the_project = any(name.split(".")[0] == package for name in imported)
    if not uses_the_project:
        return f"The script doesn't import {package}, so it can't show a problem in it."

    if any(isinstance(node, ast.Raise) for node in nodes):
        return (
            "The script raises an error itself. Leave out every raise: let the project's code "
            "fail, or compare what it returned with an assert."
        )
    for node in nodes:
        # `assert False` and `assert 1 == 2` name nothing, so they prove nothing.
        if isinstance(node, ast.Assert) and not names_in(node.test):
            return (
                "An assert has to compare a value that the project returned. If the project "
                "should raise an error, just call it, without try and except."
            )
    return None


def names_in(expression: ast.expr) -> list[str]:
    return [node.id for node in ast.walk(expression) if isinstance(node, ast.Name)]


def problem_with_result(result: SandboxResult, expected_error: str, package: str) -> str | None:
    if result.stopped_by is not None:
        return f"The script was stopped: {result.stopped_by}."
    if result.exit_code == 0:
        return "The script ended without an error."
    # Printing an error and leaving is not failing.
    if "Traceback (most recent call last)" not in result.output:
        return "The script ended by itself, not with an error."

    lines = result.output.strip().splitlines()
    # The last line that names an error: what the script died of.
    errors = [line for line in lines if re.match(r"[\w.]*(Error|Exception|Warning)\b", line)]
    died_of = errors[-1] if errors else (lines[-1] if lines else "")
    went_through_the_project = f'File "/src/{package}/' in result.output
    is_own_mistake = died_of.startswith(OWN_MISTAKES) and not went_through_the_project
    if is_own_mistake:
        return f"The script itself is wrong: {died_of}"

    # A message can span lines, so everything from the last error on counts.
    ending = result.output[result.output.rfind(died_of) :] if died_of else ""
    if " ".join(expected_error.split()) not in " ".join(ending.split()):
        return f"It failed differently: {died_of}"
    return None


# ---------- What to do next (lesson 10.4) ----------

FAIL_LOUDLY = (
    "A wrong value counts only when the script fails because of it. End the script with an "
    'assert that says what is right, like assert score == 0.5, f"wrong score {score}", without '
    "try and except, and use the beginning of that message as expected_error."
)
OR_NO_BUG = "If the output is what the documentation promises, finish with report_not_actionable."


def catches_errors(script: str) -> bool:
    return any(isinstance(node, ast.ExceptHandler) for node in ast.walk(ast.parse(script)))


def advice(script: str, result: SandboxResult, expected_error: str, package: str) -> str:
    """The one next step that fits. Saying only what went wrong leaves a small model where it
    was: it sends the same script again."""
    if result.stopped_by is not None:
        return (
            "Make the script smaller. It runs as one process without a network, so it must "
            "not wait for another one."
        )
    if result.exit_code == 0:
        if catches_errors(script):
            return (
                "The script catches the error itself, so nobody sees it fail. Remove try and "
                "except, and let the error end the script."
            )
        if expected_error in result.output:
            return f"The text you expected was printed, not raised. {FAIL_LOUDLY} {OR_NO_BUG}"
        return f"Compare the output with the issue. {FAIL_LOUDLY} {OR_NO_BUG}"
    if "PermissionError" in result.output or "Read-only file system" in result.output:
        return "Scripts may write only to /tmp: use tempfile.mkdtemp() for every folder and file."

    if "Traceback (most recent call last)" not in result.output:
        return FAIL_LOUDLY
    frames = re.findall(r'File "([^"]+)", line (\d+)', result.output)
    is_in_the_script = bool(frames) and frames[-1][0].endswith(SCRIPT)
    failed_assert = re.search(r"^AssertionError: .+", result.output, re.MULTILINE)
    if is_in_the_script and failed_assert:
        return (
            "Your assert failed. Is the value it complains about what the issue describes, and "
            "does the documentation promise another one? Then this is the proof: send the "
            f"script again with expected_error {failed_assert.group()[:120]!r}. {OR_NO_BUG}"
        )
    if is_in_the_script:
        return (
            f"Correct line {frames[-1][1]} of your script. If you don't know how {package} is "
            "used there, read one of its tests: find_tests names them."
        )
    # Never "then expect this error": the model does, and has reproduced its own mistake.
    return (
        f"The issue describes another error, so the script probably gives {package} something "
        "it doesn't accept. Keep expected_error as it is, read how the tests call this code "
        "(find_tests names them), and correct the script."
    )
