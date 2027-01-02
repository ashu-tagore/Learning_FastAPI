# 05. Roadmap

How the work is sequenced. Each milestone produces lessons **and** reference code together, so the course never describes code that doesn't exist.

## Milestones

| # | Milestone | Delivers | Status |
|---|---|---|---|
| M0 | Foundation | Context docs, repo restructure, Quarto site skeleton on GitHub Pages, CI, `atlas/` package skeleton with tooling, lesson template | Done (site publishes once Pages is enabled) |
| M1 | Parts 0-1 | 15 lessons; `atlas` CLI v0 keyword search | Done |
| M2 | Part 2 | 7 lessons; OS and network basics, GitHub client, concurrent issue fetch | Done |
| M3 | Part 3 | 12 lessons; Postgres schema, query tuning, concurrency, SQL search | Done |
| M4 | Part 4 | 16 lessons (12 ported from the original tutorial); GitHub sign-in; async API v1; web UI v1 | Done |
| D1 | Part 4 depth pass | Part 4 grows to 20 lessons, failure-first and test-first; Part 7 designed in depth ([08-depth-pass.md](08-depth-pass.md)) | Part 4 done (20 lessons, 126 tests, 94% coverage); Part 7 design fixed, written in M7 |
| M5 | Part 5 | 7 lessons; worker, queue, webhooks, storage, cache, event streams | Done: block A (5.1 to 5.3: queue, worker, scheduler, webhooks, incremental sync) and block B (5.4 to 5.7: snapshots, cache and rate limits, event stream and notifier, daily digest); 191 tests, 91% coverage |
| M6 | Part 6 | 9 lessons; providers, ingestion, hybrid search, `/ask`, evals | Done (local models by default, D28): block A (6.1 to 6.3: provider interface, cost log, fit scoring), block B (6.4 to 6.6: embeddings in pgvector, structural chunking, hybrid search, D29) and block C (6.7 to 6.9: `/ask` with citations over SSE, evaluation in CI, explain this file, D30) |
| M7 | Part 7 | 15 lessons, all local (D35); containers, CI, Postgres internals, locks, replication, backups, pooling, observability, reliability, security, privacy, performance, incident response, an optional free-host deploy | Done (D32, D35). AWS was dropped, and the part replanned. 7.14 was rehearsed locally with the free plan's limits, not deployed to a real account. What each lesson built is in [04-curriculum.md](04-curriculum.md) |
| M8 | Part 8 | 10 lessons; agent runs, sandbox, Issue Briefs, web UI v2 | Done (D45 to D51). What each lesson built is in [04-curriculum.md](04-curriculum.md) |
| M9 | Part 9 | 6 lessons; distributed systems, design docs, outbox, unguided capstone, career material | Done: 9.1 (a worker that was paused past its lease can no longer overwrite the job; the database's clock decides leases), 9.2 (nginx in front of several API processes, a first design document); 9.3 (a table that is committed with each change of a run, and a relay that publishes it), 9.4 (three AWS outages read at the source, three design problems with solutions), 9.5 (the capstone `courier/`: a spec, 24 black-box acceptance tests run in CI against a solution), 9.6 (README, demo, write-up, a contribution and GSoC plan) |
| M10 | Part 10 | 8 lessons; a better agent, measured: failure stages, a held-out benchmark, faster experiments, better feedback, context, phases, model choice | Done: block A (10.1 to 10.3: the measuring tools and the starting score), block B (10.4 to 10.6: advice after every failed script, a view of the history and prompt caching, guided phases that were measured and switched off) and block C (10.7 and 10.8: other models and thinking measured, `qwen3:8b` stays; `atlas replay`). Held-out score 4 of 36, not measurably better than at the start (D58 to D63) |

## Checkpoints

Each is a commit whose tests pass. Lessons link to commits, because tags can't be pushed from the environment the course is built in. Tags named `checkpoint-NN` may be added to the same commits at any time.

| Checkpoint | Commit |
|---|---|
| 1 | [`245b3c9`](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/245b3c9) |
| 2 | [`2bbfe3b`](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/2bbfe3b) |
| 3 | [`17c25b5`](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/17c25b5) |
| 4 | [`bee8067`](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/bee8067) |
| 5 | [`da70441`](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/da70441) |
| 6 | [`20f12f4`](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/20f12f4) |
| 7 | [`a50c3fa`](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/a50c3fa) |
| 8 | [`00cee88`](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/00cee88) |
| 9 | [`b969417`](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/b969417) |
| 10 | [`8bce892`](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/8bce892) |

## Definition of done (every milestone)

- Every lesson in the part follows the template and renders on the site without warnings.
- Reference code for the part is in `atlas/`, with tests; CI is green.
- The commit is in the table of checkpoints above, and the part's last lesson links to it.
- This table is updated in the same push.
- Any changed decision is logged in `07-decisions.md`.

## M0 in detail

1. Context docs (this folder), `README.md`, `CLAUDE.md`. Pushed to `main`.
2. Commits preserving the past: [`e5b9f60`](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/e5b9f60) (the original app) and [`c7863d7`](https://github.com/ashu-tagore/Zero-to-Production-in-FastAPI/tree/c7863d7) (the tutorial's reference solution).
3. Restructure: remove `app/` and `solutions/` from the working tree (their content returns, reshaped, in Part 4); add `course/`, `atlas/`, `web/`, `sandbox-images/`, `infra/`, `evals/`. (Learners keep their own code in a separate `my-atlas` repository; see D18.)
4. Quarto site: `course/_quarto.yml` with a docked left sidebar listing all parts and lessons, top navbar, right-hand "On this page", search, light and dark themes, code copy buttons; landing page; one fully written sample lesson (0.1) proving the template. Part overview pages and the sidebar are generated from `04-curriculum.md` by `course/_tools/generate_part_pages.py`; CI fails if they are stale.
5. GitHub Actions: `site.yml` renders Quarto and publishes to GitHub Pages; `ci.yml` runs ruff, mypy and pytest for `atlas/`.
6. `atlas/` uv project: Python 3.13, ruff, mypy, pytest, pre-commit config, empty package with a passing smoke test.

**Owner action needed for M0:** in the repo's Settings, Pages, set Source to "GitHub Actions". (Done. The repository is now called `Zero-to-Production-in-FastAPI`.)

## Work order rationale

Course order is build order. Each lesson can only use what earlier lessons taught, and the reference code at a checkpoint is exactly what a learner could have written by then. Production topics are not front-loaded because a truly-zero learner can't use them yet; instead the learner is told to start contributing to PyTorch-Ignite by hand in parallel.

## Branching

- Finished lessons go straight to `main`, in blocks of two to four with a pause for the owner's review after each (D36).
