"""Claude through the official Anthropic Python SDK (lesson 6.2).

The SDK handles authentication (ANTHROPIC_API_KEY, or an `ant auth login` profile),
retries of transient failures (connection errors, 408, 409, 429, 5xx; two by default) and
timeouts. This class only translates between Atlas's neutral types and the SDK's.

Requests go to the beta endpoint for one feature: server-side refusal fallbacks. If a
model's safety classifier declines a request, the API re-runs it on a fallback model inside
the same call, instead of returning nothing.
"""

import time
from collections.abc import Iterator
from typing import Any

import anthropic
from anthropic.types.beta import BetaMessage

from atlas.llm import (
    ChatEvent,
    ChatRequest,
    ChatResult,
    LLMError,
    Message,
    StopReason,
    TextDelta,
    ToolCall,
)

STOP_REASONS: dict[str, StopReason] = {
    "end_turn": "end",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "refusal": "refusal",
}

FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models whose refusals can fall back server-side; Haiku's can't (it has no fallback).
MODELS_WITH_FALLBACK = (
    "claude-opus-5-6",
    "claude-sonnet-5-6",
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-fable-5-2",
)


class ClaudeChat:
    provider = "anthropic"

    def __init__(
        self,
        model: str = "claude-opus-5-5",
        effort: str = "medium",
        client: anthropic.Anthropic | None = None,
    ) -> None:
        self.model = model
        # Effort trades depth of thinking against tokens and time. Claude Opus 5.5 defaults
        # to "medium" anyway; saying so keeps the choice visible and in one place.
        self.thinking = effort
        # No key in the code: the SDK reads ANTHROPIC_API_KEY or an `ant auth login` profile.
        self.client = client or anthropic.Anthropic()

    def complete(self, request: ChatRequest) -> ChatResult:
        started = time.perf_counter()
        try:
            if request.output_schema is not None:
                # parse() turns the Pydantic model into a schema Claude accepts (moving
                # constraints such as minimum and maximum into client-side checks).
                message = self.client.beta.messages.parse(
                    **self._params(request), output_format=request.output_schema
                )
            else:
                message = self.client.beta.messages.create(**self._params(request))
        except anthropic.APIError as error:
            # Raised only after the SDK's own retries have given up.
            raise LLMError(f"Claude request failed: {error}") from error
        except TypeError as error:
            raise_if_no_credentials(error)
            raise
        return self._result(request, message, started)

    def stream(self, request: ChatRequest) -> Iterator[ChatEvent]:
        started = time.perf_counter()
        extra: dict[str, Any] = {}
        if request.output_schema is not None:
            extra["output_format"] = request.output_schema
        try:
            with self.client.beta.messages.stream(**self._params(request), **extra) as stream:
                for text in stream.text_stream:
                    yield TextDelta(text)
                message = stream.get_final_message()
        except anthropic.APIError as error:
            raise LLMError(f"Claude request failed: {error}") from error
        except TypeError as error:
            raise_if_no_credentials(error)
            raise
        yield self._result(request, message, started)

    def _params(self, request: ChatRequest) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": request.max_tokens,
            "messages": as_claude_messages(request.messages),
            "output_config": {"effort": self.thinking},
        }
        if request.system:
            params["system"] = request.system
        if request.tools:
            params["tools"] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    # strict: the arguments always match the schema's shape. As with parse(),
                    # limits such as minimum move into the description; Pydantic checks them.
                    "input_schema": anthropic.transform_schema(tool.arguments),
                    "strict": True,
                }
                for tool in request.tools
            ]
            # Only an agent comes back with the same beginning, minutes later. Everybody else
            # would pay extra for storing a prompt that nobody reads again (lesson 10.5).
            params["cache_control"] = {"type": "ephemeral"}
        if self.model in MODELS_WITH_FALLBACK:
            # "default" lets the API choose the fallback model by refusal category.
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    def _result(self, request: ChatRequest, message: BetaMessage, started: float) -> ChatResult:
        # Thinking blocks come first and are empty by default; the answer is the text.
        text = "".join(block.text for block in message.content if block.type == "text")
        # The API counts as input only what the cache had no part in.
        cache_read = message.usage.cache_read_input_tokens or 0
        cache_write = message.usage.cache_creation_input_tokens or 0
        return ChatResult(
            text=text,
            provider=self.provider,
            # The model that actually answered: a fallback model, if one took over.
            model=message.model,
            input_tokens=message.usage.input_tokens + cache_read + cache_write,
            output_tokens=message.usage.output_tokens,
            stop_reason=STOP_REASONS.get(message.stop_reason or "", "other"),
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
            purpose=request.purpose,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            tool_calls=tuple(
                ToolCall(block.id, block.name, dict(block.input))
                for block in message.content
                if block.type == "tool_use"
            ),
            # exclude_unset: only what the API sent, so it goes back exactly as it came.
            provider_content=[
                block.model_dump(mode="json", exclude_unset=True) for block in message.content
            ],
        )


def as_claude_messages(messages: list[Message]) -> list[dict[str, Any]]:
    """Atlas's messages in Claude's shape: tool results are blocks inside a user message."""
    converted: list[dict[str, Any]] = []
    for message in messages:
        if message.answers is None:
            converted.append({"role": message.role, "content": claude_content(message)})
            continue
        block = {
            "type": "tool_result",
            "tool_use_id": message.answers.id,
            "content": message.content,
            "is_error": message.is_error,
        }
        # All results of one reply belong in one user message.
        previous = converted[-1]["content"]
        is_after_a_result = isinstance(previous, list) and previous[0]["type"] == "tool_result"
        if is_after_a_result:
            previous.append(block)
        else:
            converted.append({"role": "user", "content": [block]})
    return converted


def claude_content(message: Message) -> str | list[dict[str, Any]]:
    if message.provider_content is not None:
        return message.provider_content
    if not message.tool_calls:
        return message.content
    # Another provider's reply, from before the model was changed.
    blocks: list[dict[str, Any]] = []
    if message.content:
        blocks.append({"type": "text", "text": message.content})
    for call in message.tool_calls:
        blocks.append(
            {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
        )
    return blocks


def raise_if_no_credentials(error: TypeError) -> None:
    """Turn the SDK's error for missing credentials into one that says how to fix it.

    The SDK raises a plain TypeError at request time, not one of its APIError classes
    (anthropic 2.11.0; lesson 6.2). It's recognised by its message; any other TypeError
    is a bug and is left alone.
    """
    is_missing_credentials = "Could not resolve authentication method" in str(error)
    if is_missing_credentials:
        raise LLMError(
            "no Claude credentials: set ANTHROPIC_API_KEY, or run `ant auth login`"
        ) from error
