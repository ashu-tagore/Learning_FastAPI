"""The agent loop: ask, run the tool, show the result, ask again (lesson 8.1)."""

from pathlib import Path

import pytest
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from atlas.agent.codebase import MAX_LINES, Codebase, ReadFile, SearchCodebase
from atlas.agent.loop import run_agent
from atlas.agent.toolbox import Tool, ToolBox, ToolError
from atlas.llm.ollama import OllamaChat
from atlas.models import Document, Repo
from atlas.storage import read_document
from tests.fake_llm import FakeEmbeddings, FakeOllama, asks_for


class Look(BaseModel):
    """Look inside a box."""

    box: str


@pytest.fixture
def chat(fake_ollama: FakeOllama) -> OllamaChat:
    return OllamaChat("fake-chat", transport=fake_ollama.transport())


def test_the_model_sees_what_its_tools_returned(chat: OllamaChat, fake_ollama: FakeOllama) -> None:
    fake_ollama.replies += [
        asks_for(("look", {"box": "red"}), ("look", {"box": "blue"})),
        "The key is in the blue box.",
    ]
    contents = {"red": "nothing", "blue": "a key"}
    look = Tool("look", Look, lambda wanted: contents[wanted.box])

    result = run_agent(chat, ToolBox([look]), "Where is the key?")

    assert (result.stopped, result.answer) == ("answered", "The key is in the blue box.")
    seen = [m["content"] for m in fake_ollama.requests[1]["messages"] if m["role"] == "tool"]
    assert seen == ["nothing", "a key"]
    assert fake_ollama.requests[0]["tools"][0]["function"]["description"] == "Look inside a box."


def test_a_model_that_never_answers_is_stopped(chat: OllamaChat, fake_ollama: FakeOllama) -> None:
    fake_ollama.replies += [asks_for(("look", {"box": "red"})) for _ in range(10)]
    look = Tool("look", Look, lambda wanted: "nothing")

    result = run_agent(chat, ToolBox([look]), "Where is the key?", max_turns=3)

    assert (result.stopped, len(result.calls)) == ("out_of_turns", 3)


def test_a_tool_call_in_a_cut_off_reply_is_not_run(
    chat: OllamaChat, fake_ollama: FakeOllama
) -> None:
    fake_ollama.replies.append(asks_for(("look", {"box": "re"})))
    fake_ollama.done_reason = "length"
    opened: list[str] = []

    def look_inside(wanted: Look) -> str:
        opened.append(wanted.box)
        return "nothing"

    look = Tool("look", Look, look_inside)

    result = run_agent(chat, ToolBox([look]), "Where is the key?")

    assert (result.stopped, opened) == ("cut_off", [])


# ---------- What it may look at ----------


@pytest.fixture
def codebase(session: Session, tmp_path: Path) -> Codebase:
    """A repository with one file, in the test's own transaction."""
    lines = ["class Engine:", "    def run(self):", "        self.fire_event(Events.STARTED)", ""]
    lines += ["", "def stop():", "    return None"] + [f"x{n} = {n}" for n in range(200)]
    (tmp_path / "engine.py").write_text("\n".join(lines))
    repo = Repo(full_name="pytorch/ignite")
    document = read_document(repo, tmp_path, tmp_path / "engine.py")
    assert isinstance(document, Document)
    session.add(document)
    session.commit()
    factory = sessionmaker(bind=session.connection(), join_transaction_mode="create_savepoint")
    return Codebase(factory, FakeEmbeddings(), "pytorch/ignite")


def test_search_returns_places_that_read_file_understands(codebase: Codebase) -> None:
    found = codebase.search(SearchCodebase(query="fire_event"))
    assert found.startswith("engine.py:")

    assert codebase.search(SearchCodebase(query="kubernetes")).startswith("Nothing found")


def test_a_file_is_read_with_its_line_numbers(codebase: Codebase) -> None:
    text = codebase.read(ReadFile(path="engine.py", start_line=3, end_line=6))

    assert text.splitlines() == [
        "engine.py, lines 3-6 of 207",
        "    3          self.fire_event(Events.STARTED)",
        "    4  ",
        "    5  ",
        "    6  def stop():",
    ]


def test_a_long_read_is_cut_and_a_wrong_path_says_what_to_do(codebase: Codebase) -> None:
    everything = codebase.read(ReadFile(path="engine.py", start_line=1, end_line=5000))
    assert len(everything.splitlines()) == MAX_LINES + 1

    with pytest.raises(ToolError, match="no file ../.env"):
        codebase.read(ReadFile(path="../.env", start_line=1, end_line=9))
    with pytest.raises(ToolError, match="only 207 lines"):
        codebase.read(ReadFile(path="engine.py", start_line=900, end_line=950))
