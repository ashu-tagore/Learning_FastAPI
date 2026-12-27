"""The smallest useful agent: a model, some tools, and a loop (lesson 8.1).

    result = run_agent(chat, code_tools(codebase), "Which handler saves checkpoints?")

The model can't do anything but write. Asking for a tool is writing too: a name and some
arguments. This loop runs the tool, adds what it returned to the conversation, and asks
again, until the model answers instead of asking.
"""

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from atlas.agent.codebase import Codebase, ReadFile, SearchCodebase
from atlas.llm import ChatProvider, ChatRequest, ChatResult, ToolSpec, tool_result, user

SYSTEM = """You investigate a software project's code to answer a question.
Find facts with the tools; never answer from memory and never guess.
Search first, then read the most promising file before you answer.
When you know the answer, reply in at most 120 words and name the files and lines."""

# Claude thinks inside this limit too, so it is far more than an answer needs.
MAX_TOKENS = 4096


@dataclass(frozen=True)
class Tool:
    name: str
    # Its fields are the tool's arguments; its docstring is what the model reads to decide.
    arguments: type[BaseModel]
    run: Callable[[Any], str]

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, inspect.getdoc(self.arguments) or "", self.arguments)


def code_tools(codebase: Codebase) -> list[Tool]:
    return [
        Tool("search_codebase", SearchCodebase, codebase.search),
        Tool("read_file", ReadFile, codebase.read),
    ]


@dataclass(frozen=True)
class AgentResult:
    answer: str
    stopped: Literal["answered", "cut_off", "out_of_turns"]
    calls: list[ChatResult]


def run_agent(
    chat: ChatProvider, tools: list[Tool], question: str, max_turns: int = 10
) -> AgentResult:
    tools_by_name = {tool.name: tool for tool in tools}
    conversation = [user(question)]
    calls: list[ChatResult] = []

    # Never `while True`: a model that keeps asking for one more search would never stop.
    for _ in range(max_turns):
        reply = chat.complete(
            ChatRequest(
                messages=conversation,
                system=SYSTEM,
                max_tokens=MAX_TOKENS,
                tools=tuple(tool.spec for tool in tools),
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
            tool = tools_by_name[call.name]
            output = tool.run(tool.arguments(**call.arguments))
            conversation.append(tool_result(call, output))

    return AgentResult("", "out_of_turns", calls)
