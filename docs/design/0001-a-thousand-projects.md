# Atlas for a thousand projects

**Status:** proposal, not to be built yet. **Date:** 2026-12-27. **Written for:** whoever adds the tenth project (lesson 9.2).

## Summary

Atlas follows one project. This document asks what breaks if it follows 1,000, and in which order. The API isn't first: a second process doubles it. First come the initial embedding (20 days on one CPU), then the shared vector index. Nothing here should be built before about 50 projects are planned. The numbers to watch are at the end.

## Goals

- 1,000 projects of Ignite's size. An active one is at most 15 minutes behind GitHub, a quiet one at most an hour.
- A new project can be searched by words within minutes, and by meaning within a day.
- 95% of issue lists and keyword searches in under 300 ms, as now (lesson 7.12).

## Not goals

- Answers by the local model for this many people. It gives about five a minute. That is a question of money, with its own document.
- Private repositories, more than one region, or surviving the loss of a data centre.

## What we know, and what we assume

| Number | Value | Source |
|---|---|---|
| Chunks per project | 4,635 | Ignite, counted |
| Chunks with vectors and indexes | 42 MB per project, 18 MB of it the vector index | Measured, with invented vectors of the real size |
| Clone per project | 24 MB on each worker | Measured |
| Embedding a new project | 29 minutes on a CPU | Measured (6.4) |
| One round of jobs, nothing new | 0.55 s per project, plus the request for issues | Measured |
| The request for issues | 0.3 s | **Assumed** |
| Requests to GitHub | 5,000 an hour; an unchanged answer is free | GitHub's documentation (5.3) |
| One API process | 60 visits a second at most, 40 to plan with | Measured (7.12) |
| Visits | 1,000 a day per project, a fifth of them in one hour | **Assumed** |

## What happens at 1,000 projects

| Part | Needed | One of it can do | Verdict |
|---|---|---|---|
| First embedding | 1,000 x 29 min | 50 projects a day | **20 days.** Breaks first |
| Vector search | one index for all | 82 ms at 20 projects, 22 ms at one | **Gets slower with each project** |
| Rounds of jobs | 850 s of work every 900 s | 900 s | **Full**, with nothing new to do |
| API | 56 visits a second in the busy hour | 40 | Two processes |
| Requests to GitHub | at most 4,000 an hour | 5,000 | Enough, without much room |
| Database size | about 50 GB | one server | Fine |

## Proposal

In this order. Each step is useful alone.

1. **Embedding gets workers of its own.** A slice of three minutes no longer stands between a project and its sync. For the first fill, rent a machine with a graphics card, or use a hosted model. The vectors must come from the same model as the ones we have.
2. **Ask quiet projects less often.** A project without a change for a week is polled once an hour. GitHub's webhook (5.2) reports changes at once where we can install it.
3. **Partition `chunks` by project.** The table gets a `repo_id`, and each project a partition. A search then reads only its own project's vectors. For a project of Ignite's size, comparing *all* of them takes 24 ms and finds the exact answer, so most partitions need no vector index at all.
4. **Two API processes behind the balancer** (`--profile scale`), when a normal busy hour reaches 40 visits a second.

## Alternatives

| Alternative | Why not |
|---|---|
| A vector database next to Postgres | It would solve step 3, and add a second copy that can differ (9.1), with its own backups. Partitions solve it inside the system we have |
| Several database servers, projects spread over them | 50 GB fit on one server. Joins, transactions and backups across servers are a high price for nothing |
| Only the index setting `hnsw.iterative_scan` | Already on. Results are complete, but each search passes over all other projects' chunks first |
| A partition per *range of ids* | The filter is the project, so every search would still open every partition |

## Risks

- The migration rewrites `chunks`. It has to run in steps, with old and new code side by side (7.7).
- Real projects aren't equal. One ten times the size of Ignite would need a vector index in its partition.
- Two values above are assumed. If the request for issues takes a second, one worker is full at about 580 projects instead of 1,050.

## When to act

| Watch | Act at |
|---|---|
| Projects waiting for their first embedding | more than a day |
| `atlas_oldest_waiting_job_seconds` | above 15 minutes; the alert `JobsWaiting` exists |
| p95 of hybrid search, answers that weren't cached | above 300 ms |
| Visits a second in a normal busy hour | 40 |

## Open questions

- Who pays for the first fill, and may people add projects themselves?
- Does a project need its old snapshots, or only the newest?
