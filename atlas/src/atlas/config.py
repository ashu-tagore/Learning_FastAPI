"""All configuration, read once from environment variables (and an optional .env file).

Nothing else in Atlas reads os.environ. Each setting is typed and validated here,
so a missing or malformed value fails at startup with a clear message.
"""

from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings every part of Atlas may need, including the command line."""

    # hide_input_in_errors: a startup error would otherwise print every value it read,
    # secrets included, into logs (lesson 4.2 shows the leak).
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: str | None = None
    # Optional: without a token GitHub allows 60 requests an hour, with one 5,000.
    github_token: SecretStr | None = None
    # The job queue (lesson 5.1).
    redis_url: str = "redis://localhost:6379/0"
    # Where the worker keeps its clones of tracked repositories (lesson 5.1).
    repos_dir: Path = Path.home() / ".cache" / "atlas" / "repos"
    # Clones come from here; tests point it at local repositories instead of GitHub.
    git_base_url: str = "https://github.com"
    # How often the scheduler queues a sync of every repository (lesson 5.2).
    sync_interval_minutes: int = 15
    # Object storage for snapshots (lesson 5.4). Unset endpoint means Amazon S3 itself. Keys
    # are not settings: boto3 reads AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY itself, so
    # Atlas's own code never handles a key.
    s3_endpoint_url: str | None = None
    s3_region: str = "us-east-1"
    snapshot_bucket: str = "atlas-snapshots"
    # Older snapshots of a repository are deleted once this many newer ones exist.
    snapshots_kept: int = 3
    # Language models (Part 6). Ollama runs models locally and is the default; "anthropic"
    # uses Claude and needs ANTHROPIC_API_KEY (read by the SDK, not by Atlas).
    llm_provider: Literal["ollama", "anthropic"] = "ollama"
    # Unset: qwen3:1.7b on Ollama, claude-opus-5-5 on Anthropic.
    chat_model: str | None = None
    ollama_url: str = "http://localhost:11434"
    # Local models only: whether the model thinks before it answers (lesson 10.7). Off, because
    # an answer then takes two to three times as long on a CPU.
    chat_think: bool = False
    # Claude only: how hard the model thinks (low, medium, high, xhigh, max).
    llm_effort: str = "medium"
    # Embeddings for semantic search (lesson 6.4). Changing the model means re-embedding
    # everything, and a model with other dimensions needs a migration of the vector column.
    embedding_model: str = "nomic-embed-text"
    # What one person's model calls may cost in a day, in dollars (lesson 8.3). Unset: no limit.
    # With one, a model whose price Atlas doesn't know is refused. Local models cost nothing.
    daily_limit_usd: Decimal | None = Field(default=None, gt=0)
    # What one agent run may use (lesson 8.3). Copied into the run when it starts, so a
    # change is for new runs only.
    agent_max_turns: int = Field(default=15, ge=1)
    agent_token_budget: int = Field(default=200_000, ge=1)
    agent_max_minutes: int = Field(default=30, ge=1)
    # Three guided phases instead of one free agent (lesson 10.6). Off, because it solved fewer
    # cases with the local model. Measure it again with yours before you turn it on.
    agent_phases: bool = False
    # The image in which code about a repository runs (lesson 8.4). As JSON in the
    # environment. A repository without one has no sandbox.
    sandbox_images: dict[str, str] = {"pytorch/ignite": "atlas-sandbox-ignite:local"}


class ApiSettings(Settings):
    """Settings the web API needs on top. Secrets have no defaults: a missing one stops startup."""

    database_url: str
    # A read-only copy of the database for reads that may be slightly late (lesson 7.5).
    # Unset or empty: every read uses database_url.
    replica_database_url: str | None = None
    # At least 32 characters (256 bits for HS256 keys, RFC 7518): a short key can be
    # guessed, and whoever knows it can sign tokens for any user (lesson 4.8).
    secret_key: SecretStr = Field(min_length=32)
    access_token_minutes: int = 15
    refresh_token_days: int = 30
    # Browser origins allowed to call the API (lesson 4.16).
    cors_origins: list[str] = ["http://localhost:8000"]
    # GitHub sign-in (lesson 4.9). Leave unset to disable it.
    github_client_id: str | None = None
    github_client_secret: SecretStr | None = None
    # Where the ready-made web interface lives on disk; unset to serve the API only.
    web_dir: str | None = None
    # Where traces go, over the OpenTelemetry protocol (lesson 7.8), for example
    # http://localhost:4318. Unset or empty: no traces are made.
    otlp_endpoint: str | None = None
    # /metrics shows how busy Atlas is to anyone who can reach the API. Turn it off where the
    # API is public and no proxy hides it (lesson 7.14).
    serve_metrics: bool = True
    # The header in which the hosting platform's proxy names the visitor's address, such as
    # CF-Connecting-IP behind Cloudflare (lesson 7.14). Only for a header that the proxy always
    # overwrites: in any other, a visitor can write whatever they like. Unset: the address the
    # connection comes from.
    client_address_header: str | None = None
    # Shared with GitHub when creating the webhook (lesson 5.2). Unset disables the route.
    github_webhook_secret: SecretStr | None = None
    # What the email service shows when it asks whom to write to (lesson 9.5). Unset: nobody
    # may ask.
    courier_token: SecretStr | None = Field(default=None, min_length=32)
