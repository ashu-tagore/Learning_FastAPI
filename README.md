# Zero to Production in FastAPI

A course that takes you from never having written code to running a production AI backend. You build one real project, and it grows with every lesson.

**[Read the course](https://ashu-tagore.github.io/Zero-to-Production-in-FastAPI/)** · 109 lessons in 11 parts (0 to 10) · [Start with lesson 0.1](https://ashu-tagore.github.io/Zero-to-Production-in-FastAPI/part-0-start-here/01-what-is-a-backend.html)

## What you build

**Atlas** helps newcomers find their way into an open-source project, [PyTorch-Ignite](https://github.com/pytorch/ignite). It answers questions about the code, and shows the file and lines each answer comes from.

**Atlas Agents** takes a beginner's issue from that project and prepares an **Issue Brief**: a summary, the relevant code, the project's rules, and a script that reproduces the bug in a sandbox. The fix is yours to write. Atlas never posts to GitHub and never writes the fix.

![Atlas searching the code of PyTorch-Ignite for "early stopping", with the file and lines of each result](docs/images/search.png)

## Try it

You need Docker, Git and [uv](https://docs.astral.sh/uv/). Search works without any language model.

```bash
git clone https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI.git && cd Zero-to-Production-in-FastAPI/atlas
```

```bash
docker compose up -d --wait db redis && uv sync
```

```bash
export DATABASE_URL=postgresql+psycopg://atlas:atlas-dev-password@localhost:5432/atlas
```

```bash
uv run atlas init-db
```

Give it something to read, and search:

```bash
git clone --depth 1 https://github.com/pytorch/ignite.git ../../ignite
```

```bash
uv run atlas index --path ../../ignite --repo pytorch/ignite
```

```bash
uv run atlas find "early stopping" --repo pytorch/ignite --mode keyword --limit 3
```

Start the web page, then sign up at <http://localhost:8000/app/> with any address and password:

```bash
SECRET_KEY=dev-only-key-at-least-32-characters-long WEB_DIR=../web uv run uvicorn atlas.api.app:create_app --factory
```

Answers and agent runs also need a model. By default it runs on your own computer, through Ollama: see [lesson 6.7](https://ashu-tagore.github.io/Zero-to-Production-in-FastAPI/part-6-atlas-rag/07-rag-answers.html) for answers and [lesson 8.3](https://ashu-tagore.github.io/Zero-to-Production-in-FastAPI/part-8-atlas-agents/03-durable-runs.html) for the agent.

## How it works

```mermaid
flowchart LR
    U[Browser or command line] --> API[API<br/>FastAPI]
    API --> PG[(Postgres<br/>data, search, vectors)]
    API --> R[(Redis<br/>queue, cache, events)]
    R --> W[Worker<br/>sync, index, embed]
    W --> PG
    PG --> A[Agent worker]
    A --> S[Sandbox<br/>no network]
    A --> M[Language model]
    API --> M
```

The details are in [the architecture](docs/context/03-architecture.md).

## Decisions that were measured

| Decision | What the measurement showed | Lesson |
|---|---|---|
| Events go through an outbox table | With a process killed in one case of ten, publishing after the commit lost 61 of 952 events, the outbox none | 9.3 |
| The sandbox decides whether a bug is reproduced, not the model | A small model claimed a reproduction without running anything | 8.6 |
| Attacks in issue texts are made harmless by code, not by prompts | The attack worked on the agent in 4 of 4 runs, with or without warnings in the prompt | 8.8 |

All of them, with what was rejected and why: [the decision log](docs/context/07-decisions.md).

## Limits

- On a laptop, one agent run takes minutes, and small local models make mistakes: with `qwen3:8b`, 4 of 36 runs on issues it was never tuned on ended well (likely between 2% and 39%). [`evals/`](evals/README.md) shows how that's measured.
- Only PyTorch-Ignite is supported as a target project.
- Atlas doesn't check that an email address belongs to the person who signs up.
- The passwords in `compose.yml` are for your own computer only.

## Course map

| Part | Topic | What you have at the end |
|---|---|---|
| 0 | Start here: terminal, Git, GitHub | Your fork |
| 1 | Programming with Python | `atlas search` on the command line |
| 2 | Computers and the internet | Issues fetched from GitHub |
| 3 | Databases and SQL | Data in Postgres |
| 4 | Building APIs with FastAPI | Atlas API v1 and a web page |
| 5 | Background work and integrations | Automatic syncing and indexing |
| 6 | AI engineering: Atlas | Cited answers, measured quality |
| 7 | Production essentials | Atlas measured, backed up, observable and secure |
| 8 | AI engineering: Atlas Agents | Verified Issue Briefs |
| 9 | Scale and career | A service of your own, and a portfolio |
| 10 | AI engineering: A better agent (advanced) | An agent whose every change was measured, and a score you can defend |

[All 109 lessons](docs/context/04-curriculum.md)

**How to take it:** write your code in a repository of your own, `my-atlas`, which you create in lesson 1.1, and compare it with `atlas/`. That folder shows the finished state, so it's ahead of you until the end. In lesson 9.5 you build `courier` from its spec. Don't open `courier/solution/` before yours works.

## What's where

| Folder | Content |
|---|---|
| `course/` | The lessons, a Quarto site |
| `atlas/` | The project: API, workers, agent, tests |
| `courier/` | The capstone: spec, acceptance tests, one solution |
| `web/` | The ready-made web page |
| `evals/` | Questions and issues with known answers |
| `docs/context/` | [Goals, architecture, conventions, decisions](docs/context/README.md) |

## History

This began as a small [Posts API](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/e5b9f60), written to learn FastAPI. [A reference solution](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/c7863d7) for that tutorial followed, and then this course.
