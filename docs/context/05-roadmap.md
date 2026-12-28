# 05. Roadmap

How the work is sequenced. Each milestone produces lessons **and** reference code together, so the course never describes code that doesn't exist.

## Milestones

| # | Milestone | Delivers | Status |
|---|---|---|---|
| M0 | Foundation | Context docs, repo restructure, Quarto site skeleton on GitHub Pages, CI, `atlas/` package skeleton with tooling, lesson template | Done (site publishes once Pages is enabled) |
| M1 | Parts 0-1 | 15 lessons; `atlas` CLI v0 keyword search | Done (tag `checkpoint-01` pending: this environment cannot push tags) |
| M2 | Part 2 | 7 lessons; OS and network basics, GitHub client, concurrent issue fetch | Done (tag `checkpoint-02` pending: this environment cannot push tags) |
| M3 | Part 3 | 12 lessons; Postgres schema, query tuning, concurrency, SQL search | Done (tag `checkpoint-03` pending: this environment cannot push tags) |
| M4 | Part 4 | 16 lessons (12 ported from the original tutorial); GitHub sign-in; async API v1; web UI v1 | Done (tag `checkpoint-04` pending: this environment cannot push tags) |
| D1 | Part 4 depth pass | Part 4 grows to 20 lessons, failure-first and test-first; Part 7 designed in depth ([08-depth-pass.md](08-depth-pass.md)) | Part 4 done (20 lessons, 126 tests, 94% coverage); Part 7 design fixed, written in M7 |
| M5 | Part 5 | 7 lessons; worker, queue, webhooks, storage, cache, event streams | Done: block A (5.1 to 5.3: queue, worker, scheduler, webhooks, incremental sync) and block B (5.4 to 5.7: snapshots, cache and rate limits, event stream and notifier, daily digest); 191 tests, 91% coverage |
| M6 | Part 6 | 9 lessons; providers, ingestion, hybrid search, `/ask`, evals | Done (local models by default, D28): block A (6.1 to 6.3: provider interface, cost log, fit scoring), block B (6.4 to 6.6: embeddings in pgvector, structural chunking, hybrid search, D29) and block C (6.7 to 6.9: `/ask` with citations over SSE, evaluation in CI, explain this file, D30) |
| M7 | Part 7 | 15 lessons, all local (D35); containers, CI, Postgres internals, locks, replication, backups, pooling, observability, reliability, security, privacy, performance, incident response, an optional free-host deploy | Done (D32, D35): block A (7.1 containers, 7.2 CI) done; AWS dropped (D35), Part 7 replanned; block B (7.3 to 7.5, Postgres) done: 7.3 (`pg_stat_statements`, idle-transaction timeout, digest index), 7.4 (timeouts on every connection, no transaction open during outside work), 7.5 (a read replica for search and the issue list); block C (7.6 and 7.7, operating Postgres) done: 7.6 (WAL archiving, base backups, point-in-time recovery, a restore drill in CI), 7.7 (PgBouncer for the API, concurrent indexes, one transaction per migration); 7.8 done (Prometheus metrics and tested alert rules, OpenTelemetry traces in Jaeger, a Grafana dashboard with LLM cost); 7.9 done (a bulkhead and circuit breaker around the model server, total timeouts, abandoned and overdue jobs re-sent, a checked graceful shutdown); 7.10 done (a threat model, links in repositories no longer followed, login limits, a content security policy, pinned actions, secret and workflow scans in CI); 7.11 done (a data inventory, account deletion and export, a daily retention job, no personal data in logs, deletions repeated after a restore); 7.12 done (a k6 load test, a profile, the search cache checked before the model, a capacity plan); 7.13 done (a full-disk outage staged and recorded, tested runbooks for every alert, alert severities, a disk space alert, a first postmortem); 7.14 done (optional: a Render blueprint with Postgres at Neon, a CI job that publishes the checked image, migrates and deploys, switched off until the repository variable `DEPLOY` is set; `atlas check-site`); rehearsed locally behind a proxy with the free plan's limits, not yet deployed to a real account; 7.15 done (a game day script with six faults; it led to a time limit on a silent replica, restart policies, and an alert on jobs that nobody takes). **Part 7 complete** (15 lessons) |
| M8 | Part 8 | 10 lessons; agent runs, sandbox, Issue Briefs, web UI v2 | Done (Checkpoint 8): 8.1 done (a minimal agent loop with two read-only tools, on both providers), 8.2 done (a tool registry that answers mistakes, an MCP server), 8.3 done (durable runs in Postgres, an agent worker, pause, resume and cancel), 8.4 done (a sandbox container per script, an image for Ignite), 8.5 done (issue texts, fit scores kept up to date by a scheduled job, a "For you" tab), 8.6 done (the agent reproduces issues in the sandbox, Atlas judges the result; runs keep one commit), 8.7 done (Issue Briefs, approval with an explanation, live steps over SSE, the Runs tab), 8.8 done (strangers' text kept as data, rules for ending a run, an append-only history), 8.9 done (agent evals: nine cases with a known answer), 8.10 done (review; a tool that finds the tests of a file) |
| M9 | Part 9 | 6 lessons; distributed systems, design docs, outbox, unguided capstone, career material | Done (Checkpoint 9; tag pending: this environment cannot push tags): 9.1 (a worker that was paused past its lease can no longer overwrite the job; the database's clock decides leases), 9.2 (nginx in front of several API processes, a first design document); 9.3 (a table that is committed with each change of a run, and a relay that publishes it), 9.4 (three AWS outages read at the source, three design problems with solutions), 9.5 (the capstone `courier/`: a spec, 24 black-box acceptance tests run in CI against a solution), 9.6 (README, demo, write-up, a contribution and GSoC plan) |
| M10 | Part 10 | 8 lessons; a better agent, measured: failure stages, a held-out benchmark, faster experiments, better feedback, context, phases, model choice | Done (Checkpoint 10; tag pending: this environment cannot push tags): block A (10.1 to 10.3: the measuring tools and the starting score), block B (10.4 to 10.6: advice after every failed script, a view of the history and prompt caching, guided phases that were measured and switched off) and block C (10.7 and 10.8: other models and thinking measured, `qwen3:8b` stays; `atlas replay`). Held-out score 4 of 36, not measurably better than at the start (D58 to D63) |

## Definition of done (every milestone)

- Every lesson in the part follows the template and renders on the site without warnings.
- Reference code for the part is in `atlas/`, with tests; CI is green.
- A checkpoint tag `checkpoint-NN` (part number, two digits) marks the state.
- This table is updated in the same push.
- Any changed decision is logged in `07-decisions.md`.

## M0 in detail

1. Context docs (this folder), `README.md`, `CLAUDE.md`. Pushed to `main`.
2. Tags preserving the past: `posts-api-v1` (the original app) and `posts-api-solution-v1` (the tutorial's reference solution).
3. Restructure: remove `app/` and `solutions/` from the working tree (their content returns, reshaped, in Part 4); add `course/`, `atlas/`, `web/`, `sandbox-images/`, `infra/`, `evals/`. (Learners keep their own code in a separate `my-atlas` repository; see D18.)
4. Quarto site: `course/_quarto.yml` with a docked left sidebar listing all parts and lessons, top navbar, right-hand "On this page", search, light and dark themes, code copy buttons; landing page; one fully written sample lesson (0.1) proving the template. Part overview pages and the sidebar are generated from `04-curriculum.md` by `course/_tools/generate_part_pages.py`; CI fails if they are stale.
5. GitHub Actions: `site.yml` renders Quarto and publishes to GitHub Pages; `ci.yml` runs ruff, mypy and pytest for `atlas/`.
6. `atlas/` uv project: Python 3.13, ruff, mypy, pytest, pre-commit config, empty package with a passing smoke test.

**Owner action needed for M0:** in the repo's Settings, Pages, set Source to "GitHub Actions". Rename the repository to "Zero to Production in FastAPI" (suggested slug `zero-to-production-fastapi`).

## Work order rationale

Course order is build order. Each lesson can only use what earlier lessons taught, and the reference code at a checkpoint is exactly what a learner could have written by then. Production topics are not front-loaded because a truly-zero learner can't use them yet; instead the learner is told to start contributing to PyTorch-Ignite by hand in parallel.

## Branching

- Finished lessons go straight to `main`, in blocks of two to four with a pause for the owner's review after each (D36).
