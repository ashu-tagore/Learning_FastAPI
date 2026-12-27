"""Tools: whatever a model asks for, it gets an answer (lesson 8.2)."""

import pytest
from mcp import Client
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, ConfigDict, Field

from atlas.agent.loop import run_agent
from atlas.agent.mcp_server import make_server
from atlas.agent.toolbox import OUTPUT_CHARS, Tool, ToolBox, ToolError
from atlas.llm import ToolCall
from atlas.llm.ollama import OllamaChat
from tests.fake_llm import FakeOllama, asks_for


class Look(BaseModel):
    """Look inside a box."""

    model_config = ConfigDict(extra="forbid")

    box: str
    depth: int = Field(ge=1)


def look_inside(wanted: Look) -> str:
    if wanted.box == "missing":
        raise ToolError("There is no box named missing. The boxes are red and blue.")
    if wanted.box == "broken":
        raise ConnectionError("the database is gone")
    return "x" * wanted.depth


@pytest.fixture
def toolbox() -> ToolBox:
    return ToolBox([Tool("look", Look, look_inside)])


@pytest.mark.parametrize(
    ("call", "says"),
    [
        (ToolCall("1", "lok", {}), "There is no tool named lok. The tools are: look."),
        (ToolCall("1", "look", {"box": "red"}), "depth: Field required"),
        (ToolCall("1", "look", {"box": "red", "depth": 0}), "depth: Input should be greater"),
        (ToolCall("1", "look", {"box": "red", "depth": 1, "color": 2}), "color: Extra inputs"),
        (ToolCall("1", "look", {"box": "missing", "depth": 1}), "The boxes are red and blue."),
    ],
)
def test_a_mistake_is_explained_to_the_model(toolbox: ToolBox, call: ToolCall, says: str) -> None:
    answer = toolbox.run(call)

    assert says in answer.content
    assert (answer.is_error, answer.answers) == (True, call)


def test_a_failure_the_model_cannot_repair_is_raised(toolbox: ToolBox) -> None:
    with pytest.raises(ConnectionError):
        toolbox.run(ToolCall("1", "look", {"box": "broken", "depth": 1}))


def test_a_huge_result_is_cut_and_says_so(toolbox: ToolBox) -> None:
    exact = toolbox.run(ToolCall("1", "look", {"box": "red", "depth": OUTPUT_CHARS}))
    assert len(exact.content) == OUTPUT_CHARS

    too_long = toolbox.run(ToolCall("1", "look", {"box": "red", "depth": OUTPUT_CHARS * 10}))
    assert len(too_long.content) < OUTPUT_CHARS + 100
    assert too_long.content.endswith("[cut off here: ask for less at a time]")


def test_an_agent_recovers_from_its_own_mistake(toolbox: ToolBox, fake_ollama: FakeOllama) -> None:
    fake_ollama.replies += [
        asks_for(("open_box", {"box": "red"})),
        asks_for(("look", {"box": "red", "depth": 3})),
        "It says xxx.",
    ]
    chat = OllamaChat("fake-chat", transport=fake_ollama.transport())

    result = run_agent(chat, toolbox, "What is in the red box?")

    assert (result.stopped, result.answer) == ("answered", "It says xxx.")
    assert "no tool named open_box" in fake_ollama.requests[1]["messages"][-1]["content"]


def said(result: CallToolResult) -> str:
    [block] = result.content
    assert isinstance(block, TextContent)
    return block.text


@pytest.mark.anyio
async def test_an_mcp_client_gets_the_same_tools_and_the_same_mistakes(toolbox: ToolBox) -> None:
    async with Client(make_server(toolbox)) as client:
        [tool] = (await client.list_tools()).tools
        good = await client.call_tool("look", {"box": "red", "depth": 2})
        bad = await client.call_tool("look", {"box": "missing", "depth": 1})

    assert (tool.name, tool.description) == ("look", "Look inside a box.")
    assert tool.input_schema["required"] == ["box", "depth"]
    assert (said(good), good.is_error) == ("xx", False)
    assert ("red and blue" in said(bad), bad.is_error) == (True, True)
