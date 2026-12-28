"""Local models through Ollama's HTTP API (https://github.com/ollama/ollama/blob/main/docs/api.md).

Free and private: nothing leaves the machine. Slow on a CPU, and a small model makes
mistakes a large one wouldn't, which Part 6's lessons show rather than hide.
"""

import json
import random
import time
from collections.abc import Iterator
from typing import Any

import httpx

from atlas.llm import (
    ChatEvent,
    ChatRequest,
    ChatResult,
    EmbeddingPurpose,
    LLMError,
    Message,
    StopReason,
    TextDelta,
    ToolCall,
)

# Ollama's done_reason values, in Atlas's words.
STOP_REASONS: dict[str, StopReason] = {"stop": "end", "length": "max_tokens"}

# Ollama gives a model room for 4,096 tokens unless told otherwise, and silently drops the
# oldest messages beyond that. A conversation with tools grows with every result: the first
# thing to go would be the task itself (lesson 8.1). More room costs memory.
TOOLS_CONTEXT_TOKENS = 16_384

# Transient failures worth another try: the server restarting, or busy loading a model.
RETRYABLE_STATUS = {500, 502, 503, 504}
ATTEMPTS = 3
# A server that is up accepts a connection at once; only its answer may take minutes.
CONNECT_SECONDS = 5.0
# Somebody is waiting for a search. Embedding a question takes 0.03 s, or 0.3 s when Ollama
# first has to load the model; without it, search still finds words.
QUERY_SECONDS = 5.0


def retry_delay(attempt: int) -> float:
    """Up to 2, then up to 4 seconds: random, so that callers don't all return at once (5.1)."""
    return random.uniform(0, 2**attempt)


class OllamaChat:
    provider = "ollama"

    def __init__(
        self,
        model: str,
        base_url: str = "http://localhost:11434",
        timeout: float = 300.0,
        transport: httpx.BaseTransport | None = None,
        think: bool = False,
    ) -> None:
        self.model = model
        self.thinking = "on" if think else "off"
        # A long timeout: a small CPU can take minutes to read a long prompt.
        patience = httpx.Timeout(timeout, connect=CONNECT_SECONDS)
        self.client = httpx.Client(base_url=base_url, timeout=patience, transport=transport)

    def complete(self, request: ChatRequest) -> ChatResult:
        started = time.perf_counter()
        response = self._post(self._body(request, stream=False))
        data = response.json()
        return self._result(request, data, data["message"]["content"], started)

    def stream(self, request: ChatRequest) -> Iterator[ChatEvent]:
        started = time.perf_counter()
        parts: list[str] = []
        with self.client.stream(
            "POST", "/api/chat", json=self._body(request, stream=True)
        ) as response:
            if response.status_code != 200:
                response.read()
                raise LLMError(f"Ollama answered {response.status_code}: {response.text[:200]}")
            # One JSON object per line; the last one has done: true and the counts.
            for line in response.iter_lines():
                if not line:
                    continue
                data = json.loads(line)
                piece = data["message"]["content"]
                if piece:
                    parts.append(piece)
                    yield TextDelta(piece)
                if data["done"]:
                    yield self._result(request, data, "".join(parts), started)

    def _body(self, request: ChatRequest, stream: bool) -> dict[str, Any]:
        messages = [as_ollama_message(message) for message in request.messages]
        if request.system:
            messages.insert(0, {"role": "system", "content": request.system})
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            # On a CPU, thinking multiplies the wait. Said out loud either way: some models
            # think unless they are told not to.
            "think": self.thinking == "on",
            "options": {"num_predict": request.max_tokens},
        }
        if request.output_schema is not None:
            # Ollama constrains generation to this JSON schema (structured outputs).
            body["format"] = request.output_schema.model_json_schema()
        if request.tools:
            body["options"]["num_ctx"] = TOOLS_CONTEXT_TOKENS
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": written_out(tool.arguments.model_json_schema()),
                    },
                }
                for tool in request.tools
            ]
        return body

    def _post(self, body: dict[str, Any]) -> httpx.Response:
        for attempt in range(1, ATTEMPTS + 1):
            is_last = attempt == ATTEMPTS
            try:
                response = self.client.post("/api/chat", json=body)
            except httpx.TransportError as error:
                # A timeout has already cost minutes, and the model may still be busy with it.
                is_worth_retrying = not isinstance(error, httpx.TimeoutException)
                if is_last or not is_worth_retrying:
                    raise LLMError(f"cannot reach Ollama: {error}") from error
                time.sleep(retry_delay(attempt))
                continue
            should_retry = response.status_code in RETRYABLE_STATUS and not is_last
            if should_retry:
                time.sleep(retry_delay(attempt))
                continue
            if response.status_code != 200:
                raise LLMError(f"Ollama answered {response.status_code}: {response.text[:200]}")
            return response
        raise AssertionError("unreachable: the last attempt returns or raises")

    def _result(
        self, request: ChatRequest, data: dict[str, Any], text: str, started: float
    ) -> ChatResult:
        stop_reason = STOP_REASONS.get(data.get("done_reason", ""), "other")
        calls = tuple(
            ToolCall(call["id"], call["function"]["name"], call["function"]["arguments"])
            for call in data["message"].get("tool_calls", [])
        )
        # Ollama says "stop" whether the model answered or asked for a tool.
        if calls and stop_reason == "end":
            stop_reason = "tool_use"
        return ChatResult(
            text=text,
            provider=self.provider,
            model=self.model,
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
            stop_reason=stop_reason,
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
            purpose=request.purpose,
            tool_calls=calls,
        )


def written_out(schema: dict[str, Any]) -> dict[str, Any]:
    """The schema of a tool, with its nested forms in the place where they are used.

    Pydantic puts them into "$defs" and refers to them. Not every model's template passes that
    part on: Gemma was asked for a list of "$defs/CodePlace" and never told what one is.
    """
    forms = schema.get("$defs", {})

    def fill_in(part: Any) -> Any:
        if isinstance(part, list):
            return [fill_in(item) for item in part]
        if not isinstance(part, dict):
            return part
        if "$ref" in part:
            return fill_in(forms[part["$ref"].removeprefix("#/$defs/")])
        return {key: fill_in(value) for key, value in part.items() if key != "$defs"}

    filled: dict[str, Any] = fill_in(schema)
    return filled


def as_ollama_message(message: Message) -> dict[str, Any]:
    if message.answers is not None:
        return {"role": "tool", "tool_name": message.answers.name, "content": message.content}
    as_sent: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        as_sent["tool_calls"] = [
            {"type": "function", "function": {"name": call.name, "arguments": call.arguments}}
            for call in message.tool_calls
        ]
    return as_sent


# nomic-embed-text was trained with these prefixes, and works best when given them: the
# same words embed differently as a question and as a passage (lesson 6.4).
NOMIC_PREFIXES: dict[EmbeddingPurpose, str] = {
    "document": "search_document: ",
    "query": "search_query: ",
}


class OllamaEmbeddings:
    def __init__(
        self,
        model: str = "nomic-embed-text",
        dimensions: int = 768,
        base_url: str = "http://localhost:11434",
        timeout: float = 300.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.model = model
        self.dimensions = dimensions
        self.patience = httpx.Timeout(timeout, connect=CONNECT_SECONDS)
        self.client = httpx.Client(base_url=base_url, transport=transport)

    def embed(self, texts: list[str], purpose: EmbeddingPurpose) -> list[list[float]]:
        uses_prefixes = self.model.startswith("nomic-embed")
        prefix = NOMIC_PREFIXES[purpose] if uses_prefixes else ""
        body = {"model": self.model, "input": [prefix + text for text in texts]}
        # A batch of documents, embedded in the background, may take minutes.
        patience = QUERY_SECONDS if purpose == "query" else self.patience
        try:
            response = self.client.post("/api/embed", json=body, timeout=patience)
        except httpx.TransportError as error:
            raise LLMError(f"cannot reach Ollama: {error or type(error).__name__}") from error
        if response.status_code != 200:
            raise LLMError(f"Ollama answered {response.status_code}: {response.text[:200]}")
        vectors: list[list[float]] = response.json()["embeddings"]
        wrong_size = [len(vector) for vector in vectors if len(vector) != self.dimensions]
        if wrong_size:
            # The column has a fixed size; a different model needs a migration (6.4).
            raise LLMError(
                f"{self.model} returned {wrong_size[0]} dimensions, expected {self.dimensions}"
            )
        return vectors
