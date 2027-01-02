"""Three phases with their own prompt, tools and conversation (lesson 10.6)."""

from pydantic import BaseModel

from atlas.agent.phases import LOCATE_TURNS, Phase, guided, in_one_go
from atlas.agent.runs import RunState
from atlas.agent.toolbox import Tool, ToolBox
from atlas.agent.workbench import REPRODUCED
from atlas.llm import Message, ToolCall, tool_result, user

TASK = user("Investigate issue #7.")
SCRIPT = "import shop\nshop.average([])"


class Anything(BaseModel):
    """Whatever the tool needs."""


def toolbox(has_sandbox: bool = True) -> ToolBox:
    names = ["search_codebase", "read_file", "find_tests", "found_code"]
    names += ["submit_brief", "report_not_actionable"]
    names += ["run_in_sandbox", "run_tests"] if has_sandbox else []
    return ToolBox([Tool(name, Anything, lambda _: "ok") for name in names])


def phase_after(*exchanges: list[Message], has_sandbox: bool = True) -> Phase:
    return guided(lambda _: toolbox(has_sandbox))(run_after(*exchanges))


def run_after(*exchanges: list[Message]) -> RunState:
    conversation = [TASK, *(message for exchange in exchanges for message in exchange)]
    return RunState(1, "running", "a/shop", "c" * 40, conversation, 0, 15, 0, 1000, 0.0, 60, 1, 1)


def did(tool: str, answer: str, is_error: bool = False) -> list[Message]:
    arguments = {"script": SCRIPT} if tool == "run_in_sandbox" else {}
    call = ToolCall("1", tool, arguments)
    return [Message("assistant", "", tool_calls=(call,)), tool_result(call, answer, is_error)]


SEARCHED = did("search_codebase", "shop.py:1-9 average")
FOUND = did("found_code", "shop.py, lines 1-2 of 2\n    1  def average(prices):")
SHOWN = did("run_in_sandbox", f"{REPRODUCED} ZeroDivisionError")


def test_a_run_begins_by_looking_for_the_code() -> None:
    phase = phase_after(SEARCHED)

    assert phase.name == "locate"
    assert phase.conversation == [TASK, *SEARCHED]
    assert set(phase.toolbox.tools) == {"search_codebase", "read_file", "found_code"}


def test_reproducing_starts_with_the_code_and_without_the_search() -> None:
    failed = did("run_in_sandbox", "NOT reproduced.")
    phase = phase_after(SEARCHED, FOUND, failed)

    assert phase.name == "reproduce"
    opening, *said = phase.conversation
    assert opening.role == "user"
    assert opening.content.startswith(TASK.content) and "def average" in opening.content
    assert said == failed
    assert "submit_brief" not in phase.toolbox.tools and "run_in_sandbox" in phase.toolbox.tools


def test_writing_starts_with_the_code_and_the_proof() -> None:
    phase = phase_after(SEARCHED, FOUND, did("run_in_sandbox", "NOT reproduced."), SHOWN)

    assert phase.name == "write"
    (opening,) = phase.conversation
    for known in (TASK.content, "def average", SCRIPT, "ZeroDivisionError"):
        assert known in opening.content
    assert "NOT reproduced" not in opening.content
    assert "run_in_sandbox" not in phase.toolbox.tools and "submit_brief" in phase.toolbox.tools


def test_a_place_that_was_refused_ends_nothing() -> None:
    assert phase_after(did("found_code", "There is no file a.py.", is_error=True)).name == "locate"


def test_a_search_without_an_end_goes_on_with_what_was_read_last() -> None:
    reads = [did("read_file", f"file {number}") for number in range(LOCATE_TURNS)]

    assert phase_after(*reads[:-1]).name == "locate"
    phase = phase_after(*reads)
    assert phase.name == "reproduce"
    assert "file 3\n\nfile 4" in phase.conversation[0].content
    assert "file 2" not in phase.conversation[0].content


def test_a_phase_lasts_until_every_tool_of_a_reply_has_run() -> None:
    found, read = ToolCall("1", "found_code", {}), ToolCall("2", "read_file", {})
    halfway = [Message("assistant", "", tool_calls=(found, read)), tool_result(found, "shop.py")]

    assert phase_after(halfway).name == "locate"
    assert phase_after([*halfway, tool_result(read, "text")]).name == "reproduce"


def test_without_a_sandbox_nothing_is_reproduced() -> None:
    assert phase_after(FOUND, has_sandbox=False).name == "write"


def test_a_free_agent_keeps_everything_and_has_no_search_to_end() -> None:
    run = run_after(SEARCHED, FOUND, SHOWN)
    everything = in_one_go(lambda _: toolbox())(run)

    assert everything.conversation == run.conversation
    assert set(everything.toolbox.tools) == set(toolbox().tools) - {"found_code"}
