"""Who decides that an issue is reproduced: fixed rules, not the model (lesson 8.6)."""

import os
from dataclasses import replace
from typing import cast

import pytest

from atlas.agent.toolbox import ToolError
from atlas.agent.workbench import (
    RunScript,
    RunTests,
    Workbench,
    advice,
    problem_with,
    problem_with_result,
)
from atlas.sandbox import Sandbox, SandboxResult, as_tar

# A project with one bug: an empty cart has no total.
TEST = "from shop import total\n\ndef test_total():\n    assert total([2, 2]) == 2\n"
SHOP = as_tar(
    {
        "shop/__init__.py": "def total(prices):\n    return sum(prices) / len(prices)\n",
        "tests/test_shop.py": TEST,
    }
)
BUG = "from shop import total\ntotal([])\n"


@pytest.mark.parametrize(
    ("script", "problem"),
    [
        (BUG, None),
        ("import shop.cart\nresult = shop.total([1])\nassert result == 2, 'wrong'", None),
        ("total([])", "doesn't import shop"),
        ("import shopping", "doesn't import shop"),
        ("import shop\nraise ZeroDivisionError('division by zero')", "raises an error itself"),
        ("import shop\nassert False, 'division by zero'", "a value that the project returned"),
        ("import shop\nassert 1 == 2, 'division by zero'", "a value that the project returned"),
        ("import shop\nshop.total([", "not valid Python"),
    ],
)
def test_a_script_must_use_the_project_honestly(script: str, problem: str | None) -> None:
    found = problem_with(script, "shop")

    assert found is None if problem is None else problem in str(found)


def failed(output: str) -> SandboxResult:
    return SandboxResult(exit_code=1, output=output, seconds=1.0)


def traceback(last: str, inside: str = "/src/reproduce.py") -> str:
    return f'Traceback (most recent call last):\n  File "{inside}", line 2, in <module>\n{last}\n'


IN_SHOP = "/src/shop/__init__.py"


@pytest.mark.parametrize(
    ("result", "problem"),
    [
        (failed(traceback("ZeroDivisionError: division by zero", IN_SHOP)), None),
        (failed(traceback("shop.errors.ShopError: division\n  by zero", IN_SHOP)), None),
        (failed(traceback("ZeroDivisionError: division by zero")), None),
        (failed(traceback("TypeError: unsupported", IN_SHOP)), "It failed differently: TypeError"),
        (failed(traceback("NameError: name 'totl' is not defined")), "script itself is wrong"),
        (
            failed("division by zero happened\n" + traceback("KeyError: 'x'", IN_SHOP)),
            "It failed differently: KeyError",
        ),
        (failed("ZeroDivisionError: division by zero\n"), "ended by itself"),
        (SandboxResult(0, "ZeroDivisionError: division by zero\n", 1.0), "without an error"),
        (SandboxResult(137, "", 120.0, "time limit (120 seconds)"), "was stopped: time limit"),
    ],
)
def test_a_failure_counts_only_if_it_is_the_expected_one(
    result: SandboxResult, problem: str | None
) -> None:
    found = problem_with_result(result, "division by zero", "shop")

    assert found is None if problem is None else problem in str(found)


@pytest.mark.parametrize(
    ("result", "next_step"),
    [
        # The bug was on the screen, and the answer said only "without an error" (lesson 10.1).
        (SandboxResult(0, "total: 0.25\n", 1.0), "printed, not raised. A wrong value counts only"),
        (SandboxResult(0, "total: 7\n", 1.0), "Compare the output with the issue"),
        (failed("total: 0.25\n"), "A wrong value counts only"),
        (failed(traceback("PermissionError: [Errno 13] Permission denied: 'out'")), "tempfile"),
        (failed(traceback("NameError: name 'totl' is not defined")), "Correct line 2"),
        (failed(traceback("KeyError: 'x'", IN_SHOP)), "Keep expected_error as it is"),
        (SandboxResult(137, "", 120.0, "time limit (120 seconds)"), "one process"),
    ],
)
def test_every_no_says_what_to_do_next(result: SandboxResult, next_step: str) -> None:
    assert next_step in advice(BUG, result, "total: 0.25", "shop")


def test_a_crash_is_never_advised_as_the_proof() -> None:
    """A model takes the part it can do at once, and proves its own mistake (lesson 10.4)."""
    crash = failed(traceback("KeyError: 'x'", IN_SHOP))
    next_step = advice(BUG, crash, "total: 0.25", "shop")
    assert "KeyError" not in next_step and next_step.count("expected_error") == 1


def test_a_script_that_catches_the_error_is_told_to_let_it_through() -> None:
    catching = "import shop\ntry:\n    shop.total([])\nexcept Exception as e:\n    print(e)"
    printed = SandboxResult(0, "division by zero\n", 1.0)

    assert "Remove try and except" in advice(catching, printed, "ZeroDivisionError", "shop")
    assert "Remove try and except" not in advice(BUG, printed, "ZeroDivisionError", "shop")


def test_an_assert_that_failed_may_be_the_proof() -> None:
    wrong_value = failed(traceback("AssertionError: wrong total 0.25"))

    next_step = advice(BUG, wrong_value, "ValueError: bad price", "shop")

    assert "'AssertionError: wrong total 0.25'" in next_step


def test_the_next_step_is_the_last_thing_the_model_reads() -> None:
    class Quiet:
        def run(self, *anything: object) -> SandboxResult:
            return SandboxResult(0, "2.0\n", 1.0)

    bench = Workbench(cast(Sandbox, Quiet()), SHOP, "shop", runs_left=1)

    answer = bench.run_script(RunScript(script=BUG, expected_error="division by zero"))

    assert answer.splitlines()[-1].startswith("Next: ")


def test_an_import_error_inside_the_project_can_be_the_issue() -> None:
    inside = failed(traceback("ImportError: cannot import name 'cart'", IN_SHOP))
    outside = failed(traceback("ImportError: cannot import name 'cart'"))

    assert problem_with_result(inside, "cannot import name", "shop") is None
    assert problem_with_result(outside, "cannot import name", "shop") is not None


# ---------- In a real sandbox ----------


@pytest.fixture
def workbench() -> Workbench:
    image = os.environ.get("TEST_SANDBOX_IMAGE")
    if image is None:
        pytest.skip("set TEST_SANDBOX_IMAGE to run sandbox tests (see lesson 8.4)")
    return Workbench(Sandbox(image, timeout=20), SHOP, "shop", runs_left=2)


def test_a_bug_is_reproduced(workbench: Workbench) -> None:
    answer = workbench.run_script(RunScript(script=BUG, expected_error="division by zero"))

    assert answer.startswith("This FAILS AS DESCRIBED.")
    assert "ZeroDivisionError: division by zero" in answer


def test_a_failure_has_to_happen_twice() -> None:
    results = [failed(traceback("ZeroDivisionError: division by zero", IN_SHOP))]
    results.append(SandboxResult(0, "", 1.0))

    class Moody:
        def run(self, *anything: object) -> SandboxResult:
            return results.pop(0)

    bench = Workbench(cast(Sandbox, Moody()), SHOP, "shop", runs_left=2)

    answer = bench.run_script(RunScript(script=BUG, expected_error="division by zero"))

    assert answer.startswith("NOT reproduced. The second time it didn't")


def test_working_code_is_not_reproduced(workbench: Workbench) -> None:
    fine = "from shop import total\nprint(total([2, 2]))"

    answer = workbench.run_script(RunScript(script=fine, expected_error="division by zero"))

    assert answer.startswith("NOT reproduced. The script ended without an error.")
    assert "2.0" in answer


def test_the_projects_tests_can_be_run(workbench: Workbench) -> None:
    answer = workbench.run_tests(RunTests(path="tests/test_shop.py"))

    has_pytest = "No module named pytest" not in answer
    assert "1 passed" in answer or not has_pytest


def test_the_number_of_runs_is_limited(workbench: Workbench) -> None:
    with pytest.raises(ToolError, match="No sandbox runs are left"):
        replace(workbench, runs_left=0).run_tests(RunTests(path="tests/test_shop.py"))


@pytest.mark.parametrize(
    "path", ["-p evil", "../tests/x.py", "tests/a.py --rootdir=/", "tests/../setup.py", "setup.py"]
)
def test_only_test_files_can_be_named(path: str) -> None:
    with pytest.raises(ValueError):
        RunTests(path=path)
