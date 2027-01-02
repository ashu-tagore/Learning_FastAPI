"""The provider interface: Ollama and Claude behind the same neutral types (lesson 6.2)."""

import json
from dataclasses import replace
from decimal import Decimal
from typing import Any

import anthropic
import httpx
import httpx2
import pytest
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from atlas.agent.briefs import BriefDraft
from atlas.config import Settings
from atlas.llm import (
    ChatRequest,
    ChatResult,
    LLMError,
    Message,
    TextDelta,
    ToolCall,
    ToolSpec,
    tool_result,
    user,
)
from atlas.llm.calls import cost_usd, make_chat, record
from atlas.llm.claude import ClaudeChat
from atlas.llm.ollama import OllamaChat
from atlas.models import LlmCall
from tests.fake_llm import FakeOllama, asks_for, claude_message, claude_transport


class Answer(BaseModel):
    score: int


@pytest.fixture
def ollama() -> FakeOllama:
    return FakeOllama()


@pytest.fixture
def local_chat(ollama: FakeOllama, monkeypatch: pytest.MonkeyPatch) -> OllamaChat:
    monkeypatch.setattr("atlas.llm.ollama.time.sleep", lambda seconds: None)  # no real waits
    return OllamaChat("qwen3:1.7b", transport=ollama.transport())


def request(**overrides: Any) -> ChatRequest:
    return ChatRequest(messages=[user("What is an Engine?")], purpose="test", **overrides)


# ---------- Ollama ----------


def test_ollama_answer_comes_back_in_atlas_types(
    local_chat: OllamaChat, ollama: FakeOllama
) -> None:
    ollama.replies.append("It runs the training loop.")

    result = local_chat.complete(request(system="Be brief."))

    assert (result.text, result.stop_reason, result.purpose) == (
        "It runs the training loop.",
        "end",
        "test",
    )
    assert (result.input_tokens, result.output_tokens) == (42, 5)
    sent = ollama.requests[0]
    assert sent["messages"][0] == {"role": "system", "content": "Be brief."}
    assert sent["options"]["num_predict"] == 1024


@pytest.mark.parametrize("think", [False, True])
def test_a_local_model_thinks_only_when_asked_to(ollama: FakeOllama, think: bool) -> None:
    settings = Settings(chat_think=True) if think else Settings()
    ollama.replies.append("It runs the training loop.")
    chat = make_chat(settings)
    assert isinstance(chat, OllamaChat)
    chat.client = httpx.Client(base_url="http://ollama", transport=ollama.transport())

    chat.complete(request())

    assert ollama.requests[0]["think"] is think


def test_a_cut_off_answer_says_so(local_chat: OllamaChat, ollama: FakeOllama) -> None:
    ollama.replies.append("It runs the")
    ollama.done_reason = "length"

    assert local_chat.complete(request()).stop_reason == "max_tokens"


def test_structured_output_sends_the_schema(local_chat: OllamaChat, ollama: FakeOllama) -> None:
    ollama.replies.append('{"score": 4}')

    result = local_chat.complete(request(output_schema=Answer))

    assert ollama.requests[0]["format"]["properties"] == {
        "score": {"title": "Score", "type": "integer"}
    }
    assert Answer.model_validate_json(result.text).score == 4


def test_streaming_yields_pieces_then_the_totals(
    local_chat: OllamaChat, ollama: FakeOllama
) -> None:
    ollama.replies.append("It runs the loop.")

    events = list(local_chat.stream(request()))

    pieces = [event.text for event in events if isinstance(event, TextDelta)]
    assert pieces == ["It", " runs", " the", " loop."]
    assert isinstance(events[-1], ChatResult)
    assert events[-1].text == "It runs the loop."


def test_a_busy_server_is_retried(local_chat: OllamaChat, ollama: FakeOllama) -> None:
    ollama.failures = [503, 503]
    ollama.replies.append("Fine now.")

    assert local_chat.complete(request()).text == "Fine now."
    assert len(ollama.requests) == 3


def test_giving_up_raises_a_clear_error(local_chat: OllamaChat, ollama: FakeOllama) -> None:
    ollama.failures = [503, 503, 503]

    with pytest.raises(LLMError, match="Ollama answered 503"):
        local_chat.complete(request())


def test_an_unreachable_server_raises_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("atlas.llm.ollama.time.sleep", lambda seconds: None)

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused")

    chat = OllamaChat("qwen3:1.7b", transport=httpx.MockTransport(refuse))

    with pytest.raises(LLMError, match="cannot reach Ollama"):
        chat.complete(request())


# ---------- Claude ----------


def claude(respond: Any) -> ClaudeChat:
    client = anthropic.Anthropic(
        api_key="test-key",  # never sent anywhere: the transport answers in memory
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=claude_transport(respond)),
    )
    return ClaudeChat(client=client)


def test_claude_request_carries_effort_and_refusal_fallbacks() -> None:
    seen: list[dict[str, Any]] = []

    def respond(body: dict[str, Any], http: httpx2.Request) -> httpx2.Response:
        seen.append({**body, "beta": http.headers.get("anthropic-beta")})
        return httpx2.Response(200, json=claude_message("It runs the training loop."))

    result = claude(respond).complete(request(system="Be brief."))

    assert result.text == "It runs the training loop."
    assert (result.provider, result.input_tokens, result.output_tokens) == ("anthropic", 1200, 300)
    sent = seen[0]
    assert (sent["model"], sent["system"], sent["output_config"]) == (
        "claude-opus-5-5",
        "Be brief.",
        {"effort": "medium"},
    )
    assert (sent["fallbacks"], sent["beta"]) == ("default", "server-side-fallback-2026-07-01")


def test_claude_structured_output_goes_in_output_config() -> None:
    seen: list[dict[str, Any]] = []

    def respond(body: dict[str, Any], http: httpx2.Request) -> httpx2.Response:
        seen.append(body)
        return httpx2.Response(200, json=claude_message('{"score": 4}'))

    result = claude(respond).complete(request(output_schema=Answer))

    assert Answer.model_validate_json(result.text).score == 4
    output_format = seen[0]["output_config"]["format"]
    assert output_format["type"] == "json_schema"
    assert output_format["schema"]["additionalProperties"] is False
    assert seen[0]["output_config"]["effort"] == "medium"


def test_claude_refusal_is_reported_not_hidden() -> None:
    def respond(body: dict[str, Any], http: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=claude_message("", stop_reason="refusal"))

    assert claude(respond).complete(request()).stop_reason == "refusal"


def test_claude_errors_become_llm_errors() -> None:
    def respond(body: dict[str, Any], http: httpx2.Request) -> httpx2.Response:
        error = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
        return httpx2.Response(529, json=error)

    with pytest.raises(LLMError, match="Claude request failed"):
        claude(respond).complete(request())


# ---------- Cost log ----------


def result(provider: str, model: str) -> ChatResult:
    return ChatResult("text", provider, model, 1200, 300, "end", 950.0, "answer")


def test_cost_comes_from_the_price_list() -> None:
    # 1,200 input tokens at $4 per million plus 300 output tokens at $20 per million.
    assert cost_usd(result("anthropic", "claude-opus-5-5")) == Decimal("0.010800")
    assert cost_usd(result("ollama", "qwen3:1.7b")) == Decimal(0)
    assert cost_usd(result("anthropic", "claude-model-from-the-future")) is None


def test_cached_tokens_have_their_own_prices() -> None:
    call = replace(
        result("anthropic", "claude-opus-5-5"), cache_read_tokens=1000, cache_write_tokens=100
    )
    # 100 tokens at $4, 100 stored at $5, 1,000 read from the cache at $0.20, 300 out at $20.
    assert cost_usd(call) == Decimal("0.007100")


def test_calls_are_recorded(session: Session) -> None:
    record(session, result("anthropic", "claude-opus-5-5"), user_id=None)
    session.flush()

    call = session.scalars(select(LlmCall)).one()
    assert (call.purpose, call.cost_usd, call.stop_reason) == ("answer", Decimal("0.010800"), "end")


def test_claude_without_credentials_says_how_to_fix_it(monkeypatch: pytest.MonkeyPatch) -> None:
    # Regression (lesson 6.2): the SDK raised a bare TypeError at request time, and
    # `atlas llm` printed a traceback instead of a message.
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", "/nonexistent")  # no `ant auth login` profile either

    def respond(body: dict[str, Any], http: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=claude_message("unreachable"))

    client = anthropic.Anthropic(
        http_client=anthropic.DefaultHttpxClient(transport=claude_transport(respond))
    )

    with pytest.raises(LLMError, match="ANTHROPIC_API_KEY"):
        ClaudeChat(client=client).complete(request())


# ---------- Tools (lesson 8.1) ----------


class ReadLines(BaseModel):
    path: str
    first: int = Field(ge=1)


READ_LINES = ToolSpec("read_lines", "Read lines of a file.", ReadLines)


def test_ollama_gets_the_nested_parts_of_a_form_written_out(
    local_chat: OllamaChat, ollama: FakeOllama
) -> None:
    """Gemma's template drops "$defs", so a reference to it leads nowhere (lesson 10.7)."""
    form = ToolSpec("submit_brief", "Finish.", BriefDraft)
    ollama.replies.append("Done.")

    local_chat.complete(request(tools=(form,)))

    parameters = ollama.requests[-1]["tools"][0]["function"]["parameters"]
    assert "$" not in json.dumps(parameters)
    assert parameters["properties"]["code"]["items"]["required"] == [
        "path",
        "start_line",
        "end_line",
        "why",
    ]


def test_ollama_is_given_the_tools_and_room_for_their_results(
    local_chat: OllamaChat, ollama: FakeOllama
) -> None:
    ollama.replies.append(asks_for(("read_lines", {"path": "a.py", "first": 1})))

    result = local_chat.complete(request(tools=(READ_LINES,)))

    assert result.stop_reason == "tool_use"
    assert result.tool_calls == (ToolCall("call_0", "read_lines", {"path": "a.py", "first": 1}),)
    sent = ollama.requests[0]
    assert sent["tools"][0]["function"]["name"] == "read_lines"
    assert sent["tools"][0]["function"]["parameters"]["required"] == ["path", "first"]
    # Ollama's default of 4,096 tokens would silently drop the start of the conversation.
    assert sent["options"]["num_ctx"] == 16_384


def test_ollama_reads_the_whole_exchange_back(local_chat: OllamaChat, ollama: FakeOllama) -> None:
    call = ToolCall("call_0", "read_lines", {"path": "a.py", "first": 1})
    asked = Message("assistant", "", tool_calls=(call,))
    ollama.replies.append("It is empty.")

    exchange = [user("What is in a.py?"), asked, tool_result(call, "(nothing)")]
    local_chat.complete(ChatRequest(messages=exchange, tools=(READ_LINES,)))

    function = {"name": "read_lines", "arguments": {"path": "a.py", "first": 1}}
    assert ollama.requests[0]["messages"][1:] == [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"type": "function", "function": function}],
        },
        {"role": "tool", "tool_name": "read_lines", "content": "(nothing)"},
    ]


def claude_asks_twice() -> dict[str, Any]:
    """Claude thinks, then asks for two tools in one reply."""
    message = claude_message("", stop_reason="tool_use")
    message["content"] = [
        {"type": "thinking", "thinking": "", "signature": "signed-by-the-api"},
        {"type": "tool_use", "id": "toolu_1", "name": "read_lines", "input": {"path": "a.py"}},
        {"type": "tool_use", "id": "toolu_2", "name": "read_lines", "input": {"path": "b.py"}},
    ]
    return message


def test_claude_gets_strict_tools_and_its_own_words_back_unchanged() -> None:
    seen: list[dict[str, Any]] = []

    def respond(body: dict[str, Any], http: httpx2.Request) -> httpx2.Response:
        seen.append(body)
        is_first = len(seen) == 1
        reply = claude_asks_twice() if is_first else claude_message("Both are empty.")
        return httpx2.Response(200, json=reply)

    chat = claude(respond)
    asked = chat.complete(request(tools=(READ_LINES,)))
    results = [tool_result(asked.tool_calls[0], "(nothing)")]
    results.append(tool_result(asked.tool_calls[1], "no such file", is_error=True))
    exchange = [user("What is an Engine?"), asked.as_message(), *results]
    answer = chat.complete(ChatRequest(messages=exchange, tools=(READ_LINES,)))

    assert (asked.stop_reason, answer.stop_reason) == ("tool_use", "end")
    tool = seen[0]["tools"][0]
    assert (tool["strict"], tool["input_schema"]["additionalProperties"]) == (True, False)
    # Without its thinking blocks, exactly as sent, the API refuses to go on.
    assert seen[1]["messages"][1] == {
        "role": "assistant",
        "content": claude_asks_twice()["content"],
    }
    # Both results in one user message: split over two, they teach it to ask one at a time.
    blocks = seen[1]["messages"][2]["content"]
    assert [(b["tool_use_id"], b["is_error"]) for b in blocks] == [
        ("toolu_1", False),
        ("toolu_2", True),
    ]


def test_claude_stores_an_agents_prompt_and_reports_what_the_cache_did() -> None:
    seen: list[dict[str, Any]] = []

    def respond(body: dict[str, Any], http: httpx2.Request) -> httpx2.Response:
        seen.append(body)
        message = claude_message("Empty.")
        message["usage"] = {
            "input_tokens": 100,
            "cache_read_input_tokens": 9000,
            "cache_creation_input_tokens": 900,
            "output_tokens": 300,
        }
        return httpx2.Response(200, json=message)

    chat = claude(respond)
    chat.complete(request())
    reply = chat.complete(request(tools=(READ_LINES,)))

    assert "cache_control" not in seen[0]  # asked once: storing it would only cost more
    assert seen[1]["cache_control"] == {"type": "ephemeral"}
    # Everything the model read, whoever delivered it: the token budget counts on that.
    assert reply.input_tokens == 10_000
    assert (reply.cache_read_tokens, reply.cache_write_tokens) == (9000, 900)


def test_claude_can_go_on_with_another_models_conversation() -> None:
    seen: list[dict[str, Any]] = []

    def respond(body: dict[str, Any], http: httpx2.Request) -> httpx2.Response:
        seen.append(body)
        return httpx2.Response(200, json=claude_message("Empty."))

    call = ToolCall("call_0", "read_lines", {"path": "a.py", "first": 1})
    asked = Message("assistant", "", tool_calls=(call,))
    exchange = [user("What is in a.py?"), asked, tool_result(call, "(nothing)")]
    claude(respond).complete(ChatRequest(messages=exchange, tools=(READ_LINES,)))

    assert seen[0]["messages"][1]["content"] == [
        {"type": "tool_use", "id": "call_0", "name": "read_lines", "input": call.arguments}
    ]
