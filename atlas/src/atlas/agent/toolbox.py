"""Running the tools a model asks for, whatever it asks for (lesson 8.2).

    toolbox = ToolBox([Tool("read_file", ReadFile, codebase.read)])
    answer = toolbox.run(call)      # always a message for the model, also when it erred

A model misspells names, forgets arguments and invents files. Those mistakes are answers to
give back to it, not crashes: with a clear message it usually corrects itself. A broken
database is something else. The model can't repair that, so such errors are raised.
"""

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from atlas.llm import Message, ToolCall, ToolSpec, tool_result

# The conversation is sent again at every turn, so one huge result is paid for many times,
# and can push the task itself out of a small model's memory.
OUTPUT_CHARS = 8_000


class ToolError(Exception):
    """The tool couldn't do what was asked, and the model can do something about it."""


@dataclass(frozen=True)
class Tool:
    name: str
    # Its fields are the tool's arguments; its docstring is what the model reads to decide.
    arguments: type[BaseModel]
    run: Callable[[Any], str]

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, inspect.getdoc(self.arguments) or "", self.arguments)


class ToolBox:
    def __init__(self, tools: list[Tool]) -> None:
        self.tools = {tool.name: tool for tool in tools}

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(tool.spec for tool in self.tools.values())

    def only(self, *names: str) -> "ToolBox":
        """The same tools, but no others than these (lesson 10.6)."""
        return ToolBox([tool for name, tool in self.tools.items() if name in names])

    def run(self, call: ToolCall) -> Message:
        tool = self.tools.get(call.name)
        if tool is None:
            names = ", ".join(self.tools)
            return failed(call, f"There is no tool named {call.name}. The tools are: {names}.")
        try:
            arguments = tool.arguments.model_validate(call.arguments)
        except ValidationError as error:
            return failed(call, explain(error))
        try:
            output = tool.run(arguments)
        except ToolError as error:
            return failed(call, str(error))
        if len(output) > OUTPUT_CHARS:
            output = output[:OUTPUT_CHARS] + "\n[cut off here: ask for less at a time]"
        return tool_result(call, output)


def failed(call: ToolCall, reason: str) -> Message:
    return tool_result(call, reason, is_error=True)


def explain(error: ValidationError) -> str:
    problems = []
    for problem in error.errors():
        where = ".".join(str(part) for part in problem["loc"]) or "arguments"
        problems.append(f"{where}: {problem['msg']}")
    return "The arguments are not valid. " + "; ".join(problems)
