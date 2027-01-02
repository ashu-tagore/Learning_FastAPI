"""Choosing a provider from the settings, and recording what each call cost (lesson 6.2)."""

import logging
from decimal import Decimal

from sqlalchemy.orm import Session

from atlas.config import Settings
from atlas.llm import ChatProvider, ChatResult, EmbeddingProvider
from atlas.models import LlmCall

logger = logging.getLogger("atlas.llm")

DEFAULT_MODELS = {"ollama": "qwen3:1.7b", "anthropic": "claude-opus-5-5"}

# Dollars per million tokens: input, output, and input read from the prompt cache. From
# Anthropic's price list (December 2026).
# Local models cost electricity, not money: they're priced at zero.
PRICES_PER_MILLION: dict[str, tuple[Decimal, Decimal, Decimal]] = {
    "claude-opus-5-6": (Decimal("4.00"), Decimal("20.00"), Decimal("0.20")),
    "claude-sonnet-5-6": (Decimal("2.00"), Decimal("10.00"), Decimal("0.10")),
    "claude-opus-5-5": (Decimal("4.00"), Decimal("20.00"), Decimal("0.20")),
    "claude-sonnet-5-5": (Decimal("2.00"), Decimal("10.00"), Decimal("0.10")),
    "claude-haiku-5-5": (Decimal("0.10"), Decimal("0.50"), Decimal("0.01")),
}
# Storing a prompt for five minutes costs this much more than just reading it.
CACHE_WRITE_FACTOR = Decimal("1.25")


def make_chat(settings: Settings, timeout: float = 300.0) -> ChatProvider:
    """`timeout` is for local models: how many seconds one answer may take."""
    model = settings.chat_model or DEFAULT_MODELS[settings.llm_provider]
    if settings.llm_provider == "anthropic":
        # Imported here so Atlas runs without the anthropic package's import cost
        # (and without a key) when it only uses local models.
        from atlas.llm.claude import ClaudeChat

        return ClaudeChat(model=model, effort=settings.llm_effort)
    from atlas.llm.ollama import OllamaChat

    return OllamaChat(
        model=model, base_url=settings.ollama_url, timeout=timeout, think=settings.chat_think
    )


def make_embeddings(settings: Settings) -> EmbeddingProvider:
    from atlas.llm.ollama import OllamaEmbeddings

    return OllamaEmbeddings(model=settings.embedding_model, base_url=settings.ollama_url)


def price_is_known(provider: str, model: str) -> bool:
    return provider == "ollama" or model in PRICES_PER_MILLION


def cost_usd(result: ChatResult) -> Decimal | None:
    if result.provider == "ollama":
        return Decimal(0)
    prices = PRICES_PER_MILLION.get(result.model)
    if prices is None:
        logger.warning("no price for model %s; its cost is not recorded", result.model)
        return None
    input_price, output_price, cached_price = prices
    uncached = result.input_tokens - result.cache_read_tokens - result.cache_write_tokens
    total = (
        uncached * input_price
        + result.cache_write_tokens * input_price * CACHE_WRITE_FACTOR
        + result.cache_read_tokens * cached_price
        + result.output_tokens * output_price
    )
    return (total / 1_000_000).quantize(Decimal("0.000001"))


def record(session: Session, result: ChatResult, user_id: int | None) -> LlmCall:
    """Add the call to the cost log, in the caller's transaction.

    `user_id` has no default: a call that forgets its person would escape their daily limit.
    None is for calls that nobody in particular caused, such as evaluations.
    """
    call = LlmCall(
        user_id=user_id,
        provider=result.provider,
        model=result.model,
        purpose=result.purpose,
        input_tokens=result.input_tokens,
        cached_tokens=result.cache_read_tokens,
        output_tokens=result.output_tokens,
        cost_usd=cost_usd(result),
        latency_ms=result.latency_ms,
        stop_reason=result.stop_reason,
    )
    session.add(call)
    return call
