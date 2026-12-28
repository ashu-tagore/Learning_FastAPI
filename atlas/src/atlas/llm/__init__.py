"""Talking to language models (Part 6), behind one small interface.

    chat = make_chat(settings)
    result = chat.complete(ChatRequest(messages=[user("What is an Engine?")], purpose="demo"))
    print(result.text, result.input_tokens, result.output_tokens)

Two providers implement it: Ollama (local, free, the default) and Claude through the
official Anthropic SDK. Code elsewhere in Atlas sees only these neutral types, so the
provider is a setting, not a rewrite. Inside each provider, that provider's own types rule.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pydantic import BaseModel


@dataclass(frozen=True)
class ToolSpec:
    """A tool as a model sees it: when to use it, and what to fill in (lesson 8.1)."""

    name: str
    description: str
    arguments: type[BaseModel]


@dataclass(frozen=True)
class ToolCall:
    """A model asking for a tool to be run. Nothing happens until Atlas runs it."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant", "tool"]
    content: str
    # On an assistant message: the tools it asked for.
    tool_calls: tuple[ToolCall, ...] = ()
    # On a tool message: the call it answers, and whether the tool failed.
    answers: ToolCall | None = None
    is_error: bool = False
    # An assistant message exactly as its provider sent it. Claude's replies hold thinking
    # blocks that must be sent back unchanged for it to go on after a tool (lesson 8.1).
    provider_content: list[dict[str, Any]] | None = None


def user(content: str) -> Message:
    return Message("user", content)


def tool_result(call: ToolCall, content: str, is_error: bool = False) -> Message:
    return Message("tool", content, answers=call, is_error=is_error)


@dataclass(frozen=True)
class ChatRequest:
    messages: list[Message]
    system: str = ""
    # A ceiling on the answer's length. Hitting it cuts the answer off mid-sentence:
    # result.stop_reason says so (lesson 6.1).
    max_tokens: int = 1024
    # Ask for JSON matching this model's schema (lesson 6.3). The provider constrains the
    # output; the caller still validates it, because constrained isn't the same as correct.
    output_schema: type[BaseModel] | None = None
    # Tools the model may ask for (lesson 8.1). It decides whether and which.
    tools: tuple[ToolSpec, ...] = ()
    # What the call is for, recorded in the cost log: "fit_score", "answer", ...
    purpose: str = "chat"


# Why generation stopped, in Atlas's words; each provider maps its own onto these.
StopReason = Literal["end", "tool_use", "max_tokens", "refusal", "other"]


@dataclass(frozen=True)
class ChatResult:
    text: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    stop_reason: StopReason
    latency_ms: float
    purpose: str = "chat"
    # Parts of input_tokens with a price of their own: read from the provider's prompt cache,
    # and written to it (lesson 10.5).
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    tool_calls: tuple[ToolCall, ...] = ()
    provider_content: list[dict[str, Any]] | None = None

    def as_message(self) -> Message:
        """This reply as part of the conversation, for the next request."""
        return Message(
            "assistant",
            self.text,
            tool_calls=self.tool_calls,
            provider_content=self.provider_content,
        )


@dataclass(frozen=True)
class TextDelta:
    """A piece of the answer, as it is generated."""

    text: str


# A stream yields TextDeltas, then exactly one ChatResult with the totals.
ChatEvent = TextDelta | ChatResult


class ChatProvider(Protocol):
    provider: str
    model: str
    # How much the model thinks before it answers, in the provider's own words.
    thinking: str

    def complete(self, request: ChatRequest) -> ChatResult: ...
    def stream(self, request: ChatRequest) -> Iterator[ChatEvent]: ...


class LLMError(Exception):
    """The model couldn't be reached or answered with an error, after retries."""


# What a text is embedded for. Some models embed a question differently from a passage
# that might answer it (lesson 6.4).
EmbeddingPurpose = Literal["document", "query"]


class EmbeddingProvider(Protocol):
    model: str
    dimensions: int

    def embed(self, texts: list[str], purpose: EmbeddingPurpose) -> list[list[float]]: ...
