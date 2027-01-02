# 03. Architecture

This is the state after Part 8, plus what Part 9 has added so far. Earlier parts build subsets of it; [04-curriculum.md](04-curriculum.md) says which.

## Components

```mermaid
flowchart LR
  UI[Web UI<br/>static HTML/JS] -->|JSON + SSE| API
  CLI[atlas CLI] --> API
  GH[GitHub] -->|webhooks| API
  API[API service<br/>FastAPI] --> PG[(Postgres + pgvector)]
  API --> RD[(Redis<br/>cache, rate limits)]
  API -->|enqueue| Q[[Queue<br/>Redis]]
  Q --> W[Worker<br/>sync, ingest, embed]
  Q --> AW[Agent worker<br/>agent runs]
  W --> GHAPI[GitHub REST API<br/>read-only token]
  W --> OS[(Object storage<br/>SeaweedFS, S3 API)]
  W --> PG
  W --> LLM[LLM + embedding providers]
  AW --> PG
  AW --> LLM
  AW --> SB[Sandbox<br/>no network, limits]
  SB --- IMG[(Per-repo images<br/>built by CI)]
```

| Component | Responsibility | Why separate |
|---|---|---|
| API service | HTTP, auth, validation, search, Q&A streaming, run control. Async (FastAPI + async SQLAlchemy) from lesson 4.17 | Must answer in well under a second |
| Worker | GitHub sync, cloning, parsing, chunking, embedding | Jobs take seconds to minutes and must retry safely |
| Agent worker | Executes agent runs step by step | Runs take minutes, pause for approval, and need sandbox access the API must never have |
| Sandbox | Runs untrusted generated code | Isolation: no network, no secrets, hard resource limits |
| Postgres | All durable state, full-text search, vectors (pgvector) | One database keeps the course simpler than adding a vector DB |
| Scheduler and notifier | `atlas scheduler` queues syncs; `atlas notifier` turns `issue.updated` stream events into notifications | Small loops with one job each; safe to duplicate |
| Relay | `atlas relay` copies committed events from the table `outbox` to the Redis stream `atlas:events:runs` | An event about our own change must exist exactly when the change does (9.3) |
| Courier | A separate service with its own database, in `courier/`: reads the run events, asks Atlas for the recipient, sends an email. Only its solution is in the repository; it isn't part of the compose stack | The capstone: built by the learner from a spec (9.5, D56) |
| Redis | Local queue, search cache, rate limits, the `issue.updated` event stream | Fast shared state between processes |
| Object storage | Repository snapshots (`snapshots/<repo>/<commit>.tar.gz`), downloaded through presigned links | Large immutable files don't belong in Postgres or pass through the API |

The queue carries only a job id; the job's kind, repository, status, attempts and last error live in the Postgres `jobs` table. This makes jobs idempotent and inspectable (lessons 5.1 to 5.3, decision D26). A worker may end a job only while its attempt is the current one, so one that was paused past its lease changes nothing (9.1, D52). Events are different from jobs: the issues sync publishes `issue.updated` to a Redis Stream, and each feature that cares reads it with its own consumer group (lesson 5.6, decision D27).

Every change of a run's status is also an event for other services (9.3, D55), written by `change_status` in the same transaction. The contract: stream `atlas:events:runs`, fields `id` (the same for each copy), `type` (`run.status_changed`) and `data` (JSON with `run_id` and `status`). At least once; in order for each run. New fields may be added; a new meaning gets a new type.

## LLM and embedding providers

One small interface, several implementations, chosen by configuration.

```python
class ChatProvider(Protocol):
    def complete(self, request: ChatRequest) -> ChatResult: ...
    def stream(self, request: ChatRequest) -> Iterator[ChatEvent]: ...

class EmbeddingProvider(Protocol):
    model: str
    dimensions: int
    def embed(self, texts: list[str], purpose: Literal["document", "query"]) -> list[list[float]]: ...
```

| Implementation | Used for | Notes |
|---|---|---|
| `ClaudeChat` | Hosted chat, tool use, structured output | Optional (`LLM_PROVIDER=anthropic`, decision D28). Official `anthropic` Python SDK only. Default model `claude-opus-5-5`, configurable. Streaming for long outputs, adaptive thinking, `tool_choice: auto` with `strict: true` tools (forced tool choice is not supported on current models), refusal stop reason handled. |
| `OllamaChat` | Default chat (decision D28) | Ollama's HTTP API via `httpx`. Default model `qwen3:1.7b`, configurable. |
| `OllamaEmbeddings` | Default embeddings | Local, free. `nomic-embed-text` (768 dimensions), configurable. |

Every call is logged to `llm_calls` (who caused it, provider, model, purpose, input and output tokens, cost, latency). The daily limit per person (`DAILY_LIMIT_USD`, off by default, D68) is enforced from that table; rate limits are in Redis.

`ChatRequest`, `ChatResult` and `ChatEvent` are deliberately thin neutral types at the boundary. Inside each implementation we use that provider's own SDK types.

Changing the embedding model changes the vector dimensions and invalidates stored vectors, so each chunk records the embedding model name, and switching models triggers a full re-embed.

## Ingestion pipeline

```mermaid
flowchart LR
  S[Sync job<br/>new commit SHA?] -->|yes| C[Shallow clone<br/>at SHA]
  C --> D[Diff against<br/>last indexed SHA]
  D --> P[Parse changed files<br/>Markdown by heading,<br/>Python by ast symbol]
  P --> K[Chunks with path,<br/>line range, symbol]
  K --> E[Embed in batches]
  E --> DB[(chunks: text, tsvector,<br/>embedding)]
```

- Python is chunked by structure (module header, function, method as `Class.method`, class header) using `ast`, so a chunk is a complete unit with exact line numbers. Python that doesn't parse, and other text, falls back to 40-line windows; no chunk exceeds 60 lines.
- Markdown and reStructuredText are chunked by heading; a chunk's symbol is its heading path (`Install > From pip`).
- Re-indexing touches only changed files; deleted files remove their chunks. A new chunk identical to an old chunk of the same file keeps its vector.
- Embedding is its own job, `embed_repo`: batches of 16, one transaction each, about three minutes per run, then the job re-queues itself ("continued") until nothing is pending (D29).

## Retrieval and answering

1. Keyword search (Postgres full-text) and vector search (pgvector HNSW index, `hnsw.ef_search` raised to the candidate count) each return 50 candidates, filtered by repository, kind and, for vectors, embedding model.
2. Results merge with reciprocal rank fusion (k = 60). `GET /search?mode=` also offers each search alone; if the embedding model is down, search falls back to keywords and says so in `X-Search-Mode`.
3. `POST /ask` (lesson 6.7) first checks the nearest chunk's cosine similarity: below 0.6 (measured for `nomic-embed-text`), Atlas answers "I couldn't find this in the indexed code." without calling a model. Otherwise the five best fused chunks go into the prompt, numbered, after up to three earlier turns of the conversation (without their sources); the citation rule is repeated after the sources, where a small model still follows it. A follow-up is searched together with the previous question.
4. The model cites sources as `[n]`; Atlas checks each number against the sources, reports made-up ones, and stores citations as copies (path, lines, symbol, commit) so they survive re-indexing. Links point at the indexed commit on GitHub.
5. The answer streams to the client over Server-Sent Events (FastAPI's `EventSourceResponse`): `sources`, then `delta` events, then `done` or `error`. Checks that should be a 404 run in a dependency, before the stream starts. Nothing is stored unless the answer completes.

## Agent runs

A run is a state machine stored in Postgres. The agent worker advances it one step at a time, so a crash or deploy resumes from the last completed step. What comes next is never stored: it follows from the steps. Postgres is also the queue for runs (`FOR UPDATE SKIP LOCKED`, a lease of twelve minutes); jobs stay in Redis. Limits per run: 15 turns, 200,000 tokens, 30 minutes of working time, 3 attempts per step; 3 unfinished runs per user.

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running
  queued --> paused
  running --> running: tool step
  running --> paused: finishes its step
  paused --> queued: resumed
  paused --> cancelled
  running --> waiting_approval: brief drafted
  running --> not_actionable: fails the bug bar
  running --> failed: error or budget exceeded
  waiting_approval --> done: approved with explanation
  waiting_approval --> rejected
  queued --> cancelled
  running --> cancelled
  waiting_approval --> cancelled
```

The agent loop is our own code on the Messages API, not a hosted agent service, so it works with any provider (including local models) and so learners build and understand it.

**Tools** (allowlisted per run, schemas strict):

| Tool | Does | Side effects |
|---|---|---|
| `search_codebase` | Hybrid search over the indexed target | None |
| `read_file` | Read a file range from the snapshot of the run's commit | None |
| `find_tests` | The test files that cover a source file, the closest first (8.10) | None |
| `run_in_sandbox` | Run a script in the target's sandbox image and judge by fixed rules whether it ends with the expected error (`agent/workbench.py`); a success is checked twice. Every no ends with one next step, by fixed rules (10.4) | Sandboxed only |
| `run_tests` | Run one test file of the project, or one test | Sandboxed only |
| `submit_brief` | Finish with the brief's sections as structured data. Refused if a file, a line or a quote doesn't exist, if it contains code, or if no script failed as described | Moves run to `waiting_approval` |
| `report_not_actionable` | Finish without a brief, with the reason. Refused before the agent has read code and run a script, and if it contains a web address | Moves run to `not_actionable` |

What the model reads is a view of the saved steps (`agent/context.py`, 10.5): repeated requests are left out and replaced by one note at the end, except with Claude, whose history only grows and is cached. `AGENT_PHASES=true` splits a run into locating (with the extra tool `found_code`), reproducing and writing (`agent/phases.py`, 10.6). It is off, because it solved fewer cases with the local model (D61).

The model is `qwen3:8b` without thinking, chosen by a rule and a measurement (10.7, D62). `CHAT_MODEL` and `CHAT_THINK` change it. For local models, nested forms are written out where they are used, because not every model's template passes `$defs` on. `atlas replay` (`agent/replay.py`, 10.8) gives the requests of a saved run to today's tools and shows which answers changed; it never changes the run.

A model that answers in plain text is reminded to finish with one of these two, twice at most; then the run has failed. The reproduction in a brief comes from the sandbox step, never from the form. Setup commands and rules per project are written by a person (`agent/projects.py`).

Approval: at least 100 characters, no eight words in a row from the brief. `GET /runs/{id}/events` polls `run_steps` once a second, returns its connection between polls, uses the step's number as the event id (`Last-Event-ID`) and ends after ten minutes.

Text by strangers goes through `untrusted.py`: between tags in prompts, and without links, images or HTML in a brief. `run_steps` and `approvals` are append-only: a trigger refuses changes, except when the whole run is deleted with its user.

There is no tool that writes to GitHub, the network, or the host. A run keeps the commit it started with (`agent_runs.commit`) for reading and running. It has at most 8 sandbox runs, refused repetitions not counted; a project without a sandbox image gets no sandbox tools. Old snapshots are pruned (5.4), so a run that stays paused for many syncs fails when it goes on.

## Sandbox

- One image per target repo (`sandbox-images/ignite/Dockerfile`), built and tried by CI weekly: Python 3.11 (Ignite's documented dev version), CPU-only PyTorch, and only the dev dependencies needed for core areas (`engine`, `metrics`, `handlers`). The heavy experiment-tracker dependencies in Ignite's `requirements-dev.txt` are left out until a run needs them.
- The project's files aren't in the image: the worker copies the snapshot of the run's commit (lesson 5.4) into each new container.
- One container per script (`atlas/sandbox.py`, over Docker's HTTP API): no network, 2 GB, 2 CPUs, 128 processes, read-only root filesystem with 256 MB of `/tmp`, user 1000, no capabilities, no new privileges, 120 seconds counted by the worker, 1 MB of log. No host folder and no variable of the worker is passed in.
- Only `agent-worker` gets Docker's socket, which equals root on the host (accepted risk, see [09-threat-model.md](09-threat-model.md)).

## Data model

```mermaid
erDiagram
  users ||--o{ conversations : has
  users ||--o{ saved_issues : saves
  users ||--o{ agent_runs : starts
  repos ||--o{ documents : contains
  documents ||--o{ chunks : split_into
  repos ||--o{ issues : has
  issues ||--o{ saved_issues : saved_as
  issues ||--o{ agent_runs : investigated_by
  conversations ||--o{ messages : contains
  messages ||--o{ citations : cites
  agent_runs ||--o{ run_steps : made_of
  agent_runs ||--o| issue_briefs : produces
  agent_runs ||--o| approvals : needs
  run_steps |o--o| llm_calls : costs
```

| Table | Key columns |
|---|---|
| `users` | email, password_hash, github_id, github_login, role, skills_profile |
| `repos` | full_name, indexed_at, indexed_commit, embedded_at, issues_etag, issues_synced_until |
| `documents` | repo_id, path, kind (doc/code), content_hash, line_count |
| `chunks` | document_id, start_line, end_line, symbol, text, tsv, embedding, embedding_model |
| `issues` | repo_id, number, title, body, url, author, comments; open issues only, labels in tables of their own |
| `issue_fits` | user_id, issue_id, score, reasons, first_step, model, profile_hash, issue_hash |
| `issue_notes` | user_id, repo_id, issue_number (no foreign key to `issues`: notes survive a closed issue), body |
| `idempotency_keys` | user_id, key (unique together), request_path, request_hash, response_status, response_body |
| `saved_issues` | user_id, issue_id (composite key) |
| `conversations`, `messages`, `citations`, `feedback` | chat history and ratings |
| `jobs` | kind, repo_id, status, attempts, last_error, started_at, due_at, finished_at (background job state) |
| `agent_runs` | user_id, repo_id, issue_number, status, reason, turns, tokens_used, seconds_used and their limits, lease_until |
| `run_steps` | run_id, ordinal (unique together), kind (task, model, tool), content, tool_name, arguments, tool_calls, provider_content, llm_call_id |
| `approvals` | run_id (one per run), user_id, decision, explanation, decided_at |
| `issue_briefs` | run_id (one per run), sections (JSON, as submitted), script and output of the reproduction; the Markdown is rendered when read |
| `llm_calls` | user_id (null from the command line, and after the account is deleted), provider, model, purpose, tokens in, cached and out, cost_usd, latency_ms, stop_reason |

Tables that only one feature uses (`refresh_tokens`, `notifications`, `digests`, `outbox_events`, `account_deletions`) are left out here; `atlas/src/atlas/models.py` has them all.

Evaluation data is not in the database: cases, thresholds and hand grades are files in `evals/` (reviewed in pull requests like code), and each run writes a JSON report that CI keeps as an artifact (D30).

## Local development stack

`docker compose up` starts: `api`, `worker`, `agent-worker`, `postgres` (with pgvector), `redis`, `seaweedfs` (S3-compatible object storage, `weed mini`), and optionally `ollama`. Since lesson 7.1 the Atlas processes run from one image (`atlas/Dockerfile`) as compose services under the `app` profile (`docker compose --profile app up -d --build`): `migrate` runs the migrations and exits, then `api`, `worker`, `scheduler`, `notifier`, `relay` and `agent-worker` start. Plain `docker compose up -d` still starts only the backing services, for tests and the command line. Tests run against a real Postgres, not SQLite, because pgvector and full-text search are Postgres features.

## Production (Part 7)

There is no cloud deployment (D35). "Production" is the same image and compose stack, run and operated locally:

- One image for every Atlas process (lesson 7.1); CI builds and scans it on every pull request (7.2).
- Postgres is operated, not just used: query statistics and VACUUM (7.3; compose loads `pg_stat_statements` and ends sessions idle in a transaction after 15 minutes), lock and statement timeouts (7.4), a streaming read replica in compose (7.5), backups with WAL archiving, a second server restored from them and a restore drill in CI (7.6), and PgBouncer in front of it for the API only (7.7; the worker, command line and migrations connect directly).
- Metrics, traces, dashboards and alerts run as compose services under the `monitoring` profile (7.8): Prometheus scrapes the API's `/metrics`, a Postgres exporter and a disk exporter (free space on the database and backups volumes, 7.13), and checks `atlas/monitoring/alerts.yml` (unit-tested in CI); Jaeger receives the API's traces over OTLP when `OTLP_ENDPOINT` is set; Grafana reads Prometheus and, for LLM cost and jobs, the database through the read-only role `atlas_monitor`. Metrics and traces never hold what a user typed.
- A slow dependency is contained (7.9): the API calls the model server through a guard (own threads, circuit breaker; search falls back to keywords), sign-in with GitHub has a total timeout, the scheduler re-sends jobs whose message or worker was lost, and the API finishes running requests before it stops. A replica that stays silent for a second is left alone for 30 (7.15), and crashed containers are started again.
- Personal data has an inventory, [10-personal-data.md](10-personal-data.md), and an end (7.11): people can export and delete their account, the scheduler applies retention periods once a day, errors are logged without values, and deletions are repeated after a restore.
- One API process takes about 60 visits a second (three requests each) on a machine with 4 cores; its own core is the limit, not Postgres (7.12). `atlas/loadtest/visits.js` measures it, as the compose service `loadtest`. The profile `scale` puts nginx in front of several API processes (9.2, D53); two take about 120 visits a second.
- Secrets (LLM API key, GitHub token, JWT secret) come from environment variables or an untracked `.env`, never from images or git.
- Optional public site (7.14): `render.yaml` runs the API and web UI from the image CI publishes to ghcr.io, on Render's free plan (0.1 CPU, 512 MB, asleep after 15 idle minutes), with Render's free Redis and Postgres at Neon (free, 1 GB, reached directly, not through its pooler). No worker, scheduler, notifier, relay or model there: search answers by words, and questions get no answer. CI's `deploy` job migrates the database, then calls Render's deploy hook; it runs only when the repository variable `DEPLOY` is `true`.

## Security summary

The full threat model, with accepted risks and how to change each secret, is in [09-threat-model.md](09-threat-model.md).
- GitHub token: fine-grained, read-only, public repositories only.
- Issue and repository text is untrusted. It is delimited in prompts, and the agent's tools have no outward side effects, so injected instructions cannot cause harm beyond a bad brief.
- Short-lived JWT access tokens plus rotating refresh tokens; Argon2 password hashing; optional GitHub sign-in with identity scopes only; `admin` role for repository management.
- Per-user rate limits and an optional daily limit on the cost of model calls. Requests of more than 1 MB are refused while they arrive.
- Every agent step and approval is in an append-only audit trail.
