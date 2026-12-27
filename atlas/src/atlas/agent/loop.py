"""The smallest useful agent: a model, some tools, and a loop (lesson 8.1).

    result = run_agent(chat, code_tools(codebase), "Which handler saves checkpoints?")

The model can't do anything but write. Asking for a tool is writing too: a name and some
arguments. This loop runs the tool, adds what it returned to the conversation, and asks
again, until the model answers instead of asking.
"""

from dataclasses import dataclass
from typing import Literal

from atlas.agent.codebase import Codebase, ReadFile, SearchCodebase
from atlas.agent.toolbox import Tool, ToolBox
from atlas.llm import ChatProvider, ChatRequest, ChatResult, user

SYSTEM = """You investigate a software project's code to answer a question.
Find facts with the tools; never answer from memory and never guess.
Search first, then read the most promising file before you answer.
When you know the answer, reply in at most 120 words and name the files and lines."""

# Claude thinks inside this limit too, so it is far more than an answer needs.
MAX_TOKENS = 4096


def code_tools(codebase: Codebase) -> ToolBox:
    return ToolBox(
        [
            Tool("search_codebase", SearchCodebase, codebase.search),
            Tool("read_file", ReadFile, codebase.read),
        ]
    )


@dataclass(frozen=True)
class AgentResult:
    answer: str
    stopped: Literal["answered", "cut_off", "out_of_turns"]
    calls: list[ChatResult]


def run_agent(
    chat: ChatProvider, toolbox: ToolBox, question: str, max_turns: int = 10
) -> AgentResult:
    conversation = [user(question)]
    calls: list[ChatResult] = []

    # Never `while True`: a model that keeps asking for one more search would never stop.
    for _ in range(max_turns):
        reply = chat.complete(
            ChatRequest(
                messages=conversation,
                system=SYSTEM,
                max_tokens=MAX_TOKENS,
                tools=toolbox.specs,
                purpose="agent",
            )
        )
        calls.append(reply)
        conversation.append(reply.as_message())
        if reply.stop_reason == "end":
            return AgentResult(reply.text, "answered", calls)
        # Cut off or refused: a tool call in such a reply may be incomplete, so none is run.
        if reply.stop_reason != "tool_use":
            return AgentResult(reply.text, "cut_off", calls)
        for call in reply.tool_calls:
            conversation.append(toolbox.run(call))

    return AgentResult("", "out_of_turns", calls)
