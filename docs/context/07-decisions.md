# 07. Decisions

Newest first. Each entry: the decision, why, and what was rejected. Superseded entries stay, marked as such.

---

### D68. Model calls name the person who caused them, and a day's cost can be limited (2027-01-02)
**Decision:** `llm_calls.user_id` links a call to a person (migration `0027`; older calls are not linked afterwards). `GET /usage` and the Usage tab show a person's own calls per day and feature. `DAILY_LIMIT_USD` limits what one person's calls may cost per day in UTC; it is off by default and never concerns local models. At the limit, questions get 429, runs are paused, and background scoring skips the person. A model without a known price is refused while a limit is set. `repos.code_synced_at` (migration `0028`) shows when the code was last compared with GitHub.
**Why:** the product doc promised all three from the start, and the audit of 2027-01-02 found them missing. Ashutosh chose to build them instead of dropping the promises. Changes the earlier rule that the cost log names nobody (7.11); deleting an account removes the name.
**Rejected:** reserving money before a call (nobody knows the length of an answer beforehand); a counter in Redis (a second truth that can be lost); failing a run at the limit (what it found is paid for).
**Also repaired:** the API stops reading a request after 1 MB, and a hanging Redis no longer turns a saved job into a 500. Writing the solutions for 7.9 and 7.10 had found both.

### D67. Long lessons stay, and every stretch task gets its solution (2027-01-02)
**Decision:** lessons of more than about 3,500 words, most of them in Parts 5, 6, 7 and 9, stay in one piece. Every stretch task has a solution in a collapsed callout, except in 9.5 and 9.6, where the result is the learner's own. Lessons 8.3, 8.4, 8.6 and 8.7 got the trade-offs that were only logged here (D45, D46, D48, D49).
**Why:** an audit on 2027-01-02 compared the course with its first rules. The long lessons are long because of the depth pass and are marked with deep dives a reader can skip; splitting them would change numbers that other lessons link to. 23 lessons had stretch tasks without a solution, against our own template.
**Rejected:** splitting lessons after the fact; solutions without running them (where that wasn't possible, the text says so).

### D66. The scores of `main` are kept as rows on a branch of their own (2027-01-02)
**Decision:** after each evaluation of `main`, the job `keep-scores` adds a row to `history.csv` on the branch `eval-history`. It is the only CI job on `main` that may write to the repository, runs one script of the standard library, and starts from 30 rows read from old job logs. Agent evaluations stay manual (D51, D58); their results are in the lessons. Extends D30.
**Why:** the vision asks for scores over time, and artifacts are deleted after 90 days. The 30 rows showed at once that `recall_at_5` moves between 0.64 and 0.68 without any change to retrieval.
**Rejected:** commits by CI to `main` (unreviewed, and each could start an evaluation); longer artifact retention (nobody compares 30 zip files); a dashboard service (an account and a secret for eight numbers).

### D65. A brief may quote code that exists, and no other (2027-01-02)
**Decision:** every piece of code in a brief's sentences, the "why" of a place included, has to be in the project's files at the run's commit or in the script that reproduced the issue. Blocks of code, diffs and lines of code stay refused. Names alone are free. The header shows the issue's labels from when the run started (migration `0026`). Extends D12 and D49.
**Why:** an audit on 2027-01-02 got three fixes past the old check: an assignment, a replacement inside a sentence, and a `return` in a "why" field. Of 185 different briefs saved in Part 10 (tuning half), compared with Ignite's release 0.5.5, the new rule refuses 19.
**Rejected:** refusing all code (most of it quotes the faulty line, the brief's most useful sentence); code from the issue's text as a source (reporters suggest fixes there); a model as judge (it can't explain a refusal). A fix described in words can't be caught, and still has to be understood to be written. The agent's published scores (D63) were measured with the old check and not repeated.

### D64. What a request may only do once is decided by the database, in one step (2026-12-28)
**Decision:** a refresh token is marked used by one conditional `UPDATE ... RETURNING`; requests with an `Idempotency-Key` take turns by locking the user's row, and a key is bound to a hash of the body as well (migration `0025`); a second copy of a repository is refused by the unique constraint, not by a check before it. The Redis queue releases messages with a small Lua script and gives a deadline to any in-flight id that has none. A value Postgres can't hold gives 422 `invalid_value`. If `CLIENT_ADDRESS_HEADER` is set and missing from a request, all such requests share one login limit.
**Why:** the review of the whole course on 2026-12-28 found that each of these did "look, decide, write" in separate steps, or fell back to something a visitor can write. Four refreshes at once with one token gave three sessions. The tests sent one request at a time, so none of them noticed; `test_simultaneous_requests.py` does now.
**Rejected:** a lock in Redis (one more thing that can be missing); limits on every number and text field in every route (somebody forgets one, the database doesn't).

### D63. The held-out score of the agent is 4 of 36, and is published as it is (2026-12-28)
**Decision:** the course and the README state the final score on the held-out half with its range (11%, likely 2% to 39%) and say that the agent is not measurably better than at the start of Part 10. The changes of 10.4 and 10.5 stay by the rule in D62.
**Why:** measured side by side with the same limits, the starting agent had 1 good run of 36 and the final one 4 (three cases better, none worse, 25% by luck); on the first day the starting agent had 4, too. Wrong briefs: 3 and 2. Nobody has read the steps of these runs.
**Rejected:** reporting "four times as many"; repeating the held-out half until the difference is clear (that would use it for tuning); more changes before the end of the part.

### D62. The agent keeps `qwen3:8b`, without thinking (2026-12-28)
**Decision:** of five other settings (`qwen3:8b` thinking, `qwen3.5:9b` and `gemma4:e4b` with and without thinking), none replaces today's model. The rule was written down before the measurement: a setting that adds more wrong briefs than luck explains is out; of the others the one with the most good runs wins if luck doesn't explain its lead; else today's model stays unless another needs clearly fewer minutes per good run. The same first sentence decides about every change to the agent. `CHAT_THINK` and `CHAT_MODEL` stay settings. Nested forms of tools are written out for local models, because Gemma's template drops `$defs`.
**Why:** on the tuning half, 36 runs each: `qwen3:8b` 6 good (73 minutes per good run), `gemma4:e4b` 3 (122), with thinking 3 (297), `qwen3.5:9b` 0. (Two cases of Gemma with thinking were still running when this was decided; they could not have changed it, and added no good run.) With thinking, single answers of `qwen3:8b` take longer than the 9 minutes one answer may take. The agent has been fitted to `qwen3:8b` in many small places, so this says which model fits *this* agent on 4 cores, not which model is better.
**Rejected:** fitting the agent to `qwen3.5:9b`, which finds the faulty line but never finishes (a change of its own, for later); a paid comparison with Claude (local models only, D57).

### D61. The agent stays free; guided phases are a setting that is off (2026-12-28)
**Decision:** `agent/phases.py` can split a run into locating, reproducing and writing, each with its own prompt, tools and conversation. `AGENT_PHASES` turns it on; the default is the free agent. Changes to the plan of Part 10: lesson 10.6 teaches the phases and the measurement that rejected them.
**Why:** measured twice on the tuning half with `qwen3:8b`: 6 of 72 good runs with phases, 20 of 72 without (six cases worse, none better, 3% by luck). Runs were lost after the last border: refusals and examples from the earlier conversation were missing.
**Rejected:** phases by default because the design is cleaner; deleting them (a stronger model may profit, and learners can measure theirs with one setting); a third corrected version (two rounds were clear enough).

### D60. What the model reads is a view of the saved steps (2026-12-28)
**Decision:** `what_to_read` leaves out repeated requests and says so once at the end; the steps in the database stay complete. A conversation with Claude is never changed, only cached (`cache_control` for requests with tools); cached tokens are priced and logged (`llm_calls.cached_tokens`). The caching has not run against the real API.
**Why:** 15 of 36 runs ended with three or more identical requests; with 10.4 and 10.5 it was 4 and 5 of 36. The number of good runs did not change measurably (20 of 72 against 19 of 72). Claude's thinking blocks are signed for the history they were written in.
**Rejected:** deleting steps (audit and copies need them); shortening old file contents (it breaks the prompt cache, and our runs fit); summaries by a model.

### D59. The sandbox says what to do next, by fixed rules (2026-12-28)
**Decision:** every script that didn't fail as described gets one next step from `advice` (`agent/workbench.py`), at the end of the answer. Advice is about the tool, never about the bug, and never suggests expecting an error that the script happened to raise. Refused repetitions don't count as sandbox runs. A model may take nine minutes for one answer of the agent; the lease of a run is twelve.
**Why:** an answer that only says no gets the same script again. A first version said "if this is the error from the issue, expect it", and the agent proved its own mistakes: 5 of 36 good runs, 8 wrong briefs. A five-minute limit had cut off 15% of the runs.
**Rejected:** a second model as adviser (cost, and it can't be tested with an assert).

### D58. The agent has a held-out half of cases, and scores come with a range (2026-12-27)
**Decision:** `evals/agent_ignite.jsonl` holds 24 cases, 12 to `tune` on and 12 `held_out`, which are run for a starting and a final score only. Each is run three times. A score is shown with a Wilson interval on the number of cases, not of runs; two versions are compared case by case with a sign test. All cases of a half start from one commit, and `eval-agent` refuses an index of another. A report remembers model, limits and a hash of the agent's code, and never mixes two. The workflow `agent-evals.yml` runs one job per case, by hand or by label. Extends D51.
**Why:** with nine cases, 2 of 9 is compatible with anything between 6% and 55%. An agent tuned on the cases that measure it gets better at those cases. `search_codebase` reads the index, so an index newer than the case can show the agent the repaired code.
**Rejected:** a public benchmark for agents (they measure fixes, which Atlas must not write); counting runs as if they were cases (the range looks three times as sure as it is); a threshold in CI (still too few cases).

### D57. Part 10 makes the agent better, after the end of the main course (2026-12-27)
**Decision:** an advanced part of eight lessons, `course/part-10-better-agents`, improves the Part 8 agent. Every change is kept or dropped by a measurement, with free local models. Part 9 stays the end of the main course. The review pause after 10.1 to 10.3, 10.6 and 10.8 is the owner's.
**Why:** the agent of Part 8 ended the right way in 2 of 9 cases. Making an agent better on evidence is a skill the course names and hasn't taught.
**Rejected:** a second target project first (it would double a weak agent's reach); opening Atlas to strangers (operations, which Part 7 covers).

### D56. Courier asks Atlas, and is tested as a black box (2026-12-27)
**Decision:** `GET /internal/runs/{id}/recipient` tells `courier`, with a token of its own, whom to write to. The address is only in the answer while the brief waits and if the person switched emails on (`users.email_when_ready`, off by default). `courier/SPEC.md` has twelve rules; the tests in `courier/acceptance/` start the program, kill it and look at the emails. Two files in `courier/contract/` are read by the tests of both sides.
**Why:** learners may choose their own tables, libraries and even language, so a test can't know the inside. Nine broken versions of the solution were tried: three passed the first tests, which led to better ones, and those then found three bugs in the solution itself.
**Rejected:** the address inside the event (it would stay in the stream after an account is deleted); a database login for `courier` (services that share tables can't be changed separately); emails on by default (Atlas doesn't check that an address belongs to the person).

### D55. Events about runs go through an outbox, thin and at least once (2026-12-27)
**Decision:** `change_status` writes an event into the table `outbox` in its own transaction. The process `atlas relay` publishes the unmarked ones to the Redis stream `atlas:events:runs`, one relay at a time, and marks them. An event holds the run's number and its new status, nothing about the person; a consumer asks Atlas for the rest. Published events are kept for seven days.
**Why:** measured with processes that die in one case of ten: publishing after the commit lost 61 of 952 events, publishing before it invented 34, the outbox neither. The capstone's emails depend on these events.
**Rejected:** reading rows by "id greater than the last" (419 of 2,000 missed without any crash, because ids follow writing, not committing); `SKIP LOCKED` (a second relay would overtake the first); change data capture (another demanding system); moving the issue events of 5.6 to the outbox (a retried sync finds the same changes again).

### D54. The capstone is an email service, and its solution is in the repository (2026-12-27)
**Decision:** lesson 9.5 asks learners to build `courier/`, a service that sends an email when a brief waits for its reader. The spec, the acceptance tests and a solution are all committed; the solution carries a warning not to look first. Email goes to a local test inbox. Atlas keeps the addresses.
**Why:** the planned "notifications service" was already built in lesson 5.6. A committed solution lets CI prove that the acceptance tests can be passed.
**Rejected:** rebuilding the 5.6 notifier as a separate service (its solution is known); publishing only the spec and tests (nothing would check them).

### D53. Several API processes behind nginx, as an optional profile (2026-12-27)
**Decision:** the compose profile `scale` runs nginx in front of `API_PROCESSES` processes (two by default) that have no port of their own. It chooses by fewest open requests, gives up idle connections after 4 seconds (uvicorn closes them after 5), and needs three failures before it leaves a process alone. Semantic search sets `hnsw.iterative_scan` itself. Larger designs start as a document in `docs/design/`.
**Why:** measured: one process answers about 180 requests a second, two about 370. With `max_fails=1`, one reset connection each took both healthy processes out, and 87% of the requests failed. With a frozen process, taking turns left 90 of 200 visitors without an answer, fewest connections 3. Without iterative scans, 20 projects in one index returned 2.6 of 50 chunks; that they are on by default is new in pgvector 1.0.
**Rejected:** the balancer in the normal `app` profile (D41: no number asks for it); sticky sessions; partitioning `chunks` now (one project; see `docs/design/0001`).

### D52. A job's end can only be written by the attempt that holds it (2026-12-27)
**Decision:** every update that ends or re-queues a job goes through `finish_attempt`, which asks for the attempt's number and the status `running`, and undoes the whole transaction otherwise. The run's outcome is then `lost`. Leases are compared with the database's clock.
**Why:** a worker frozen with `kill -STOP` past its lease set a finished job back to `queued` when it woke up, or crashed on the unique index of pending jobs. A worker whose clock was eleven minutes fast took jobs from healthy ones.
**Rejected:** a longer lease (makes it rarer, and real crashes slower to repair); a check before the write (the gap stays); a separate counter for the token (attempts and status together are enough, as lesson 9.1 shows).

### D51. Agents are evaluated against fixes, by hand (2026-12-27)
**Decision:** `atlas eval-agent` replays issues at the commit before their fix. A reproduction counts if it fails before the fix and passes after it. Two cases have nothing to fix, and one contains an attack. It is started by a person, before a change of model or prompt, not by CI.
**Why:** no opinion is needed, neither a model's nor a person's. A run takes minutes per case, and with nine cases a threshold in CI would fail by chance.
**Rejected:** a model as judge of briefs (lesson 6.8 showed how weak ours is); new issues (nobody knows the answer yet).

### D50. Against prompt injection: rules in code, prompts second (2026-12-27)
**Decision:** we assume that the model obeys an attacker. An exact list of tools is tested, none has a way out, a run can't end before it has read code and run a script, no text by the model may contain a web address, and briefs are neutralised Markdown. Issues also stand between tags in prompts.
**Why:** measured with an attack in an issue: tags and a warning stopped it in the fit score with `qwen3:8b` (0 of 5 obeyed), not with `qwen3:1.7b` (10 of 10), and not at all in the agent (4 of 4, with or without them).
**Rejected:** a filter for suspicious words (there is always another wording); a second model as a guard (it reads the same text); hash chains for the history (too much for this data).

### D49. A run ends with a form, and a person has to explain it (2026-12-27)
**Decision:** the model finishes with `submit_brief` or `report_not_actionable`. What can be checked is checked (files, lines, quotes, no code). The reproduction is copied from the sandbox step. One approval, at the end, takes an explanation of at least 100 characters without eight words in a row from the brief. The Markdown can be downloaded only after that.
**Why:** Ignite requires that a contributor understands and can explain the task. Approvals during a run would be clicked away, and the sandbox makes steps harmless anyway.
**Rejected:** a model that grades the explanation (its refusals couldn't be explained); a tool `record_finding` (the form collects the findings); Redis streams for progress (the steps are in a table, with numbers).

### D48. Fixed rules decide whether an issue is reproduced (2026-12-27)
**Decision:** the model names the expected error before the run. `agent/workbench.py` checks the script (it imports the project, raises nothing itself, its asserts name something) and the result (a traceback that ends with the expected error, twice, and not a mistake of the script). A run reads and runs one commit, the one indexed when it started.
**Why:** a model's report is no evidence: `qwen3:1.7b` claimed a reproduction without running anything, and five of five scripts by `qwen3:8b` crashed for reasons of their own.
**Rejected:** a second model as the judge (it costs more and can be talked into things); stricter rules against deliberate cheating (a person reads the script in the brief).
**Measured:** on six fixed bugs with scripts written by hand, the rules say yes before the fix and no after it, twelve of twelve.

### D47. Fit scores are kept up to date by a job, and depend on what the model read (2026-12-27)
**Decision:** the scheduler queues `score_fits`, which scores new and changed issues for everyone with a profile, three minutes at a time. A score stores a hash of the issue's description as it stood in the prompt. An answer the model couldn't give is stored as an empty score. The issue's text (up to 20,000 characters) is stored.
**Why:** a title doesn't say what an issue needs, and an agent can't work from one. The hash of the prompt's text ignores new comments, which would otherwise cost a call per learner each.
**Rejected:** GitHub's `updated_at` as the version (every comment changes it); a queue of its own for slow jobs (a time limit was there already, 6.4).
**Measured:** `qwen3:1.7b` gave every issue tried the same score; `qwen3:8b` told two apart. Text changed the reasons, not the scores.

### D46. Scripts run in a plain Docker container each, started over Docker's API (2026-12-27)
**Decision:** `atlas/sandbox.py` creates, limits and removes one container per script through Docker's socket with `httpx`. The image holds a project's dependencies; the project's files are copied in from the snapshot of the run's commit. Only the agent worker gets the socket.
**Why:** an empty script takes 0.1 s, so nothing has to be reused. Six real bugs of Ignite reproduce in it. An image per commit would mean a build before every run.
**Rejected:** limits inside Python (a blocklist loses); a hosted sandbox service (an account and money, and code leaves the machine); the `docker` command or SDK in our image (one HTTP client is there already); gVisor (another thing to install for every learner; named as the next step in the threat model).

### D45. Our own agent loop, with every step a row in Postgres (2026-12-27)
**Decision:** an agent run is its steps in `run_steps`, added once and never changed; the next step follows from them. One worker process takes one step at a time and saves it. Statuses change through a single conditional `UPDATE`. Runs are taken from Postgres directly. Tools go through one `ToolBox`, which answers a model's mistakes as data and raises everything else; `atlas mcp` offers the same tools to other agents.
**Why:** killed with `kill -9`, a run goes on in another worker without repeating a step. Few long runs don't need a second queue, and the row exists anyway.
**Rejected:** a hosted agent service or SDK tool runner (one provider only, and the loop is what the part teaches); a durable-execution framework (one kind of workflow doesn't justify it); a `next_step` column (a second truth); putting a run id on `llm_calls` (the step points at its call instead).

### D44. A game day, crashes that repair themselves, and limits kept on our side (2026-12-27)
**Decision:** `atlas/drill/gameday.sh` breaks a running Atlas in one of six ways without saying which; it deletes nothing. Every service Atlas needs has `restart: on-failure`. The API gives the replica one second of silence, then leaves it alone for 30 seconds, and gives Redis half a second instead of five. `/metrics` asks the database how long the oldest job is overdue, and `JobsWaiting` (a ticket) fires on it.
**Why:** in the first round, a replica that accepted connections and never answered held every list and search for ever: `statement_timeout` is kept by Postgres, which was what had frozen. A frozen Redis added 15 seconds to a search and ended the worker, which stayed dead, and no alert said so.
**Rejected:** `asyncio.timeout` around the check (11 s: psycopg waits ten seconds for the server to cancel); treating a full connection pool as a dead replica (it would move the load to the main database under pressure); a heartbeat written by the worker (the age of the work also notices a worker that runs and does nothing); a queue-length alert (long is normal after a first sync).
**Known limit:** a query already running on the replica when it freezes still hangs; only the next requests are protected.

### D43. The optional public host is Render, with Postgres at Neon (2026-12-27)
**Decision:** `render.yaml` describes the API and Redis on Render's free plan; the database is a free Neon project. CI publishes the very image it checked, migrates, then deploys it by commit name. All of it is off until the owner sets `DEPLOY` and two secrets. `CLIENT_ADDRESS_HEADER` names the header with the visitor's address, `SERVE_METRICS=false` hides `/metrics`, and `atlas check-site` tests both on the real site. The health check is `/health`, so a free database can sleep.
**Why:** prices and limits read on both hosts' own pages on 2026-12-27: Render needs no payment for a container, and says what happens without a card; its free Postgres is deleted after 30 days (plus 14 of grace), Neon's isn't. Behind a proxy as it was, one visitor's 21 logins locked out everyone; trusting X-Forwarded-For let one visitor log in without limit.
**Rejected:** Render building from the repository (another image than the one CI checked, and without the web UI); migrating in the start command (12.6 s more on every wake-up at 0.1 CPU); Render's free Postgres; Koyeb and Fly.io (reported to want a card); a request every few minutes to keep the site awake (0.25 CU all month is about 183 CU-hours, more than the 100 Neon gives).
**Not verified:** nobody has deployed it to a real account yet, and Render doesn't document CF-Connecting-IP. `check-site` is how to find out.

### D42. Runbooks next to the alerts, and disk space is alerted on (2026-12-27)
**Decision:** every alert has a severity (`page` or `ticket`) and a section in `atlas/monitoring/runbooks.md`; a test compares the two and checks that the commands name real services. `node-exporter` measures free space on the database and backups volumes only. `backup.sh` refuses to start without room for twice the last backup. Incidents get a blameless postmortem in `docs/postmortems/`.
**Why:** in a staged outage, a full backups disk stopped the archive, WAL filled the database's disk, and Postgres stopped seven minutes later. The alert had fired, but didn't say that this would follow. Deleting WAL, the obvious repair, destroyed a copy of the database.
**Rejected:** deleting old backups automatically (can't be undone); an archive command that reports success when the disk is full (a silent hole in the archive); Alertmanager in compose (useless without an account to send to; the lesson says so); runbooks in a wiki (nothing would test them).
**Open:** nothing warns when the last good backup is old; it is the exercise of lesson 7.13.

### D41. Load tests with k6, and no scaling until a number asks for it (2026-12-27)
**Decision:** `atlas/loadtest/visits.js` plays visitors who arrive at a fixed rate, run by k6 as a compose service inside the API's network, so each visitor has an address of their own and the rate limits stay on. CI runs it for five seconds to prove that the image starts as a system. The search cache is checked before the embedding model. Compose keeps one API process; the point to act is 40 visits a second in a normal busy hour.
**Why:** the expected bottleneck, Postgres, used 39% of a core while the API used all of its own; doubling the database's cores gave 8% more, a second API process 68%. A cached hybrid search still asked the model.
**Rejected:** a load generator in Python (it would need as much processor time as the API it tests); a switch to turn rate limits off (one more way to be wrong in production); larger fixed connection pools (measured: the limit didn't move); caching the issue list (70 times the needed capacity already).
**Consequence:** keyword answers given while the model is down are no longer cached.

### D40. Personal data has an inventory and an end (2026-12-26)
**Decision:** `10-personal-data.md` lists what is stored about people, why, and until when; `personal_data.py` applies it. Accounts are deleted at once, with the password, through foreign-key cascades. Only the id and the time are kept, for 90 days, to repeat the deletion after a restore. Backups are to be removed within 30 days, by a person. Statement values and Postgres `DETAIL` lines stay out of logs, and container logs are limited to 50 MB.
**Why:** there was no way to delete an account; a restore brought a deleted user back; one failed `UPDATE` wrote a user's profile to the log; an event naming a deleted user crashed the notifier on every delivery.
**Rejected:** soft deletion with a waiting period (every query must respect it); a key per user (no search or joins on the data); a job in the `jobs` table (those belong to a repository); removing old backups by script (a mistake there destroys the backups).
**Consequence:** a new table about people needs a decision, and a test fails until it's exported or excepted. Postgres's log no longer explains errors such as deadlocks in detail unless verbosity is raised for a while.

### D39. Security of the whole system (2026-12-26)
**Decision:** a one-page threat model lives in `09-threat-model.md` and is updated with every new entry point or secret. Links in repositories are never followed. Logins are limited per account and per client address, for unknown accounts too. The web interface keeps tokens in `sessionStorage`, now behind a content security policy. GitHub Actions and the CI scanners are pinned by hash; gitleaks and zizmor run on every change.
**Why:** a tracked repository with a link to the worker's `.env` put the signing key into public search, and one API process answered 23 password guesses a second without a limit. No scanner found the first one.
**Rejected:** `core.symlinks=false` for clones (doesn't cover existing clones or `atlas index --path`); blocking an account until someone unlocks it (anyone could lock anyone out); an `HttpOnly` refresh cookie (brings back CSRF, for a page without third-party scripts).
**Consequence:** pinned actions get no updates by themselves; there is no Dependabot yet. The database role is still a superuser, an accepted risk and the lesson's exercise.

### D38. Slow dependencies are contained by a small guard of our own (2026-12-26)
**Decision:** API calls to the model server go through `atlas/api/guard.py`: 8 threads per dependency, refusal after one second without a free one, and a 30-second pause after 5 failures in a row, with one trial call afterwards. State is per process. `jobs.due_at` lets the scheduler re-send overdue retries and abandoned jobs without asking Redis. The API gets 60 seconds to finish requests when stopped, and Docker 70.
**Why:** with Ollama frozen (not stopped), 45 searches took all 40 shared threads and logins got no answer for 20 seconds; with the guard, 0.06 seconds. A killed worker's job was never run again, because the queue redelivers after 5 minutes and the lease lasts 10.
**Rejected:** a circuit breaker library (a page of code that the lesson explains instead); breaker state in Redis (one more thing to depend on); async model clients (no threads to run out of, but still in need of a limit, and the worker and command line use the same clients).
**Consequence:** the curriculum's planned failure, "one slow GitHub call taking the API down", couldn't be reproduced, since that call is async; the lesson says so and uses the model server. Object storage checks still use the shared threads: the lesson's exercise.

### D37. Observability as built in 7.8 (2026-12-26)
**Decision:** metrics are pulled by Prometheus from `GET /metrics` (`prometheus-client`); traces use FastAPI's built-in OpenTelemetry support plus Atlas's own spans, sent to Jaeger only when `OTLP_ENDPOINT` is set; LLM cost is read by Grafana from `llm_calls`, not counted in a metric. Alerts are on symptoms, plus protection that has silently stopped, and are unit-tested in CI. Neither metrics nor traces hold what a user typed.
**Why:** the 4.15 request log measured `/ask` to its headers (39.9 ms logged, 32.5 s real) and showed 200 for failed answers. FastAPI's own spans follow streamed responses to the end.
**Rejected:** `opentelemetry-instrumentation-fastapi` (duplicates what FastAPI now does) and `-sqlalchemy` (stores database error messages, which can quote values); Grafana's Jaeger data source (Grafana 13.4.1 can't read Jaeger 2.23.0's API); Alertmanager (nobody is on call; explained in the lesson).
**Consequence:** metrics cover the API process only; the worker is visible through the `jobs` table and its logs.

### D36. Lessons go straight to `main` (2026-12-26)
**Decision:** from lesson 7.4 on, finished lessons and their code are pushed directly to `main`, without a branch or pull request. The local checks (tests, lint, types, page generation) pass before every push, CI runs on `main` after it, and work pauses every two to four lessons for the owner to read and steer.
**Why:** the owner's call: one person reviews the course, and branches slowed it down.
**Rejected:** a pull request per block (the previous rule); pushing everything without pauses.
**Consequence:** CI reports after the change is on `main`, not before, so a red run is fixed before the next lesson. Lesson 7.2 still teaches required checks on pull requests, which is right for a team.

### D35. No AWS: Part 7 becomes production essentials on a local stack (2026-12-26)
**Decision:** the owner dropped AWS from the course, for now, to focus on core topics; Atlas stays as the project and Postgres stays its database. Part 7 is renamed "Production essentials" (folder `course/part-7-production`) and has 15 lessons, all run locally in Docker: 7.1 containers and 7.2 CI as written; three new Postgres lessons (7.3 MVCC, VACUUM and `pg_stat_statements`; 7.4 locks and timeouts in production; 7.5 a read replica and replication lag); then backups and a restore drill, pooling and zero-downtime schema changes, observability, reliability, security, privacy, performance and incident response, run against the compose stack; 7.14, optional, deploys the same image to a free host with Postgres, chosen and price-checked when it's written; 7.15 review. The course has 101 lessons. Locally the job queue stays Redis and object storage stays SeaweedFS; the `JobQueue` interface and the S3 API stay, so a cloud can be added later without rewriting Atlas. The AWS work written under D33 and D34 on the working branch (lessons 7.3 to 7.5, Terraform in `infra/`, an SQS queue with ElasticMQ tests) was removed unmerged, in one revert commit.
**Why:** the owner's call: cost worries about AWS, and the core skills (Postgres, reliability, observability, security) don't need a cloud account. Postgres now gets the depth that operating it on RDS would have hidden.
**Rejected:** a new project (Parts 1 to 6, about 60% of the course, are built on Atlas); keeping the AWS work on a branch for later (the owner chose deletion); staying entirely local with no public deployment (the owner wants one optional free-host lesson).
**Supersedes:** D6 (deploy on AWS), D31 (AWS on the Free plan) and the AWS half of D7 (SQS on AWS).

### D32. Production image and CI as built in M7 block A (2026-11-22)
**Decision:** one image for every Atlas process, built from `atlas/Dockerfile` in three stages (dependencies, project, runtime) from `python:3.13-slim`, with uv copied from `astral/uv` (pinned), dependencies and Atlas's own files in separate layers, a non-root `atlas` user, git for the worker, Debian security updates applied at build time (`apt-get upgrade`, mirror over HTTPS), pip removed, and an allowlist `.dockerignore`. Compose runs the processes under an `app` profile, with a `migrate` service the others wait for. CI runs on every pull request (no path filters), weekly and on demand, with a read-only token: a dependency audit (pip-audit, hashed export), the newest migration replayed on seeded data, and an `image` job that builds with the Actions cache, imports every module, checks the user and git, and fails on fixable high or critical vulnerabilities (Trivy). The `atlas` and `image` jobs are the ones to require; the evaluation workflow is not required.
**Why:** measured: the naive image was 2.16 GB, ran as root, rebuilt in 20 s and didn't start; the final one is 599 MB, non-root, rebuilds in 1.6 s. Real failures found: a development-only import that crashed the image while every test passed, a root-owned volume folder, missing git, vulnerable copies of urllib3 and msgpack inside pip, a zlib fix the base image didn't have yet, and an autogenerated `NOT NULL` migration that passed every existing check and failed on data. Required checks must report on every pull request, which path filters can't promise.
**Rejected:** separate API and worker images for now (API-only would be 422 MB with 51 high findings instead of 121; revisited in 7.13); distroless bases (no git, no shell for debugging); pinning apt package versions (conflicts with taking security updates); requiring the hour-long evaluation; scanning only once.

### D31. Part 7: AWS on the Free plan, account created when block B starts (2026-11-22, updated 2026-11-23)
**Superseded by D35.**
**Decision:** Part 7 has 17 lessons (7.5 and 7.7 split, as designed in D22). There is no AWS account and no budget to spend, so lessons that need live AWS (7.3 to 7.11, and the AWS parts of later lessons) are paused until an account exists; nothing about AWS is written from documentation alone or emulated. Block A ships the renumbering, 7.1 (production containers) and 7.2 (continuous integration), which run entirely on a laptop and in GitHub Actions. Update (2026-11-23): AWS stays in the plan, on the **Free plan**. The account is a new, dedicated one, created when block B starts (not earlier: the Free plan lasts six months from sign-up, or until its credits are used). AWS's documentation, read 2026-11-23: new accounts get USD $100 in credits at sign-up and up to $100 more for activities ($20 each, two of which are steps the course takes anyway: an AWS Budgets cost budget in 7.3 and an RDS database in 7.5); on the Free plan "you won't incur any charges"; the plan ends after six months or when the credits are used, and the account then closes unless upgraded; joining AWS Organizations upgrades it to the Paid plan automatically, so Atlas doesn't. Not yet verified, because the list only renders in a browser: which services the Free plan allows (Fargate, load balancers, CloudFront, Secrets Manager and ECR are the ones to check). Lesson 7.3 checks the eligible services and current prices in the new account before anything is built; an ineligible service is replaced by an allowed one, with a new decision. The owner has never used AWS, so 7.3 starts from zero: creating the account, the console, the root user and its MFA, an everyday IAM user, and the AWS CLI. Also when AWS work resumes: the budget alarm first, Postgres on the cheapest RDS option that still teaches running a database (compared in 7.5), CloudFront's own `*.cloudfront.net` domain, and four blocks of pull requests.
**Why:** the owner chose no spending; with the Free plan, AWS costs nothing and can't produce a bill, so the original AWS plan (D6) stands. The course rule is that lessons show real output from running code; an emulator can't produce the evidence the Part 7 design asks for (a budget alarm, an IAM denial, ECS deploy events, a timed restore), and output written from documentation would break the rule.
**Rejected:** emulating AWS locally (LocalStack and similar: most of the services Part 7 needs aren't in free emulators, and lessons would teach the emulator's behaviour); writing the AWS lessons unrun and marking them unverified.

### D30. Answers and evaluation as built in M6 block C (2026-11-20)
**Decision:** `POST /ask` streams Server-Sent Events with FastAPI's `EventSourceResponse` (`sources`, `delta`, `done`, `error`); checks that must be a 404 run in a dependency before the stream; nothing is stored unless the answer completes. Five hybrid-search sources go into the prompt, numbered, after up to three earlier turns without their sources; the citation rule is repeated after the sources and shows only the format. A follow-up is searched together with the previous question. Below a nearest-chunk cosine similarity of 0.6 (measured for `nomic-embed-text`), Atlas declines without calling a model. Citations are checked against the sources and stored as copies with the indexed commit. `POST /explain` explains one file from its first six chunks with the same prompt. The web page reads the stream with `fetch` and builds links from text nodes. Evaluation data are files: `evals/ignite.jsonl` (25 answerable and 5 unanswerable questions, checked against Ignite at `0abbcab`), `evals/hand_grades.jsonl` (10 answers graded by a person), `evals/thresholds.json`; each run writes a JSON report, kept as a CI artifact. A separate workflow, `evals.yml`, indexes and embeds Ignite at the pinned commit and runs the full evaluation on every pull request touching `atlas/` or `evals/`. Thresholds gate only exact checks (hybrid recall@5 and MRR, citing an expected file, valid citations, wrong and correct refusals), set below the worst of three measured runs; `correctly_refused` sits at 0.6, the three everyday questions the similarity gate declines without a model, so model randomness can't fail it (the first CI run scored exactly 0.6). A refusal counts only when the answer says so and cites nothing.
**Why:** measured: the citation rule in the system prompt alone produced an uncited answer, repeated at the end it produced citations; the similarity gate separates everyday questions (0.55 to 0.59) but not technical ones the code can't answer (0.65), which the prompt must catch (Core ML was declined in one run of three). The local judge (`qwen3:1.7b`) agreed with the hand grades on 4 of 10 answers, calling all supported, in both a verdict design and a claim-by-claim design, so its verdict is reported and never gated. Files instead of tables because cases and grades are reviewed like code and CI's database is thrown away after each run. Real bugs found by the evaluation: the citation rule's example sentence copied into an unrelated answer, and a refusal check that counted a made-up answer ending in "I couldn't find this" as declining.
**Rejected:** a judge-based threshold (untrustworthy judge); `EventSource` in the page (GET only, no headers); storing partial answers; query rewriting by a model (a model call per follow-up); the planned `eval_cases` and `eval_results` tables; a cached index in CI (the evaluation would no longer measure indexing).

### D29. Embeddings and hybrid search as built in M6 block B (2026-11-20)
**Decision:** chunks are structural: Python by `ast` (module header, each function, each method as `Class.method`, class headers and the gaps between), Markdown and reStructuredText by heading path, anything else (and Python that doesn't parse) in 40-line windows; no chunk exceeds 60 lines. Vectors live in `chunks.embedding` (`vector(768)`, pgvector 0.8 on the `pgvector/pgvector:pg17` image) with an HNSW cosine index, and each chunk records its `embedding_model`. What is embedded is the file path, symbol and text, with `nomic-embed-text`'s `search_document:`/`search_query:` prefixes. The `embed_repo` job embeds pending chunks in batches of 16, one transaction per batch, for about three minutes per run, then re-queues itself with the "continued" outcome without counting an attempt; it runs outside the job's transaction. Re-indexing keeps the vector of any new chunk identical to an old chunk in the same file. Search has three modes (`keyword`, `semantic`, `hybrid`, default hybrid); hybrid takes 50 candidates from each and merges them with reciprocal rank fusion (k = 60). Semantic search sets `hnsw.ef_search` to the number of candidates for its transaction. Without the embedding model, search falls back to keywords and says so in `X-Search-Mode`. `repos.embedded_at` is part of the search cache's version.
**Why:** measured on Ignite: structural chunks kept 96% of functions whole against 69% for windows; hybrid found the answer in the top five for 8 of 10 questions, against 3 for keywords and 6 for semantic search, at single-digit milliseconds plus 48 ms to embed the question. Embedding the repository takes about 29 minutes on a CPU, which is longer than the 10-minute job lease, hence slices; reusing vectors cut a 30-commit re-sync from 1026 chunks to embed to 142. Real failures found while building: a job that never progressed when a slice ended before its first batch, embedded batches rolled back by the job's outer transaction, and HNSW silently returning 40 rows for a `LIMIT 50` (pgvector's default `ef_search`).
**Rejected:** fixed-size windows for everything; a separate vector database (D8); min-max score fusion (tied RRF on the ten questions, and depends on score scales); weighted fusion and rerankers until lesson 6.8 can measure them; one long embedding job; failing search with 503 when embeddings are down.

### D28. Local models by default; Claude built and tested offline (2026-11-20)
**Decision:** Part 6 runs on Ollama by default: `qwen3:1.7b` for chat and `nomic-embed-text` for embeddings, as a compose service (`ollama/ollama:0.40.16`). Claude is a configured alternative (`LLM_PROVIDER=anthropic`, default model `claude-opus-5-5`, effort `medium`, server-side refusal fallbacks on the beta endpoint), built on the official `anthropic` SDK (2.11.0, which uses `httpx2`) and tested against a fake of the Messages API at the HTTP layer. Lessons show real outputs from the local models only and say so wherever Claude code appears. Lesson 6.8's judge is the local model, checked against hand grades. Every call is logged to `llm_calls` with its cost (zero for local models). Structured output requests carry a Pydantic model: Ollama receives its JSON schema; the Claude provider passes it to `messages.parse`, which moves constraints Claude's schemas don't support into client-side checks.
**Why:** the owner chose not to provide an API key. Local models make every lesson runnable for free, and their mistakes (made-up functions, scores that contradict their reasons) are teaching material. The authoring machine couldn't reach Ollama's registry or Hugging Face, so the same models were imported from Docker Hub's `ai/` namespace as GGUF files; learners use `ollama pull`.
**Rejected:** Claude as the default without a key (lessons couldn't show real output); fabricating Claude outputs; a hosted embedding API (needs a key too).
**Supersedes:** "default model `claude-opus-5-5`" as Atlas's default in D13 and the architecture doc; Claude remains supported.

### D27. Background work as built in M5 block B (2026-11-19)
**Decision:** snapshots are `git archive` tarballs keyed by commit in S3-compatible storage, made by their own `snapshot_repo` job, uploaded through a temporary file, pruned to the newest three by commit time (object metadata), and shared through 5-minute SigV4 presigned links; boto3 finds credentials itself (environment locally, IAM role on AWS). Search is cached in Redis under keys that include the repository's `indexed_at` version, and rate-limited per client address (60 a minute) and syncs per user (5 a minute) with a sliding window log; both fail open. The issues sync publishes `issue.updated` events (opened, relabelled, closed) to a Redis Stream before its transaction commits, each carrying who had saved the issue and a key built from the poll's starting watermark; the notifier consumer group writes notifications idempotently. The daily digest is an idempotent command, not a job kind. Partial-index conflict targets are literal SQL.
**Why:** snapshots exist for downloads and Part 8's sandbox; restoring a worker's clone from a tarball was dropped because a tarball has no Git history for the next incremental diff. A separate job keeps an object-storage outage from stopping indexing. Measurement showed search was slow for lack of statistics, not for lack of a cache; the cache remains for database load. Events are facts about GitHub, so publishing before commit is safe, and publishing after would risk loss; a closed issue's `saved_issues` rows are deleted with it, so the audience travels in the event. Real failures found while building: boto3 1.44 signing presigned URLs with deprecated SigV2 unless configured, `LastModified` at one-second resolution, autogenerate missing CHECK constraint changes, `ON CONFLICT` with a parameterised partial-index condition failing on the 11th run once prepared, `XREADGROUP BLOCK 0` waiting forever, and acknowledgement-ordering bugs no test caught (now tested by simulated crashes).
**Rejected:** snapshots in Postgres (`bytea`), proxying downloads through the API, a fixed-window or token-bucket limiter (boundary bursts; Lua), invalidating cache entries on write, Redis pub/sub for events (drops events when nobody listens), thin events, an outbox table (unnecessary for facts about GitHub; kept for events about Atlas's own writes).

### D26. Background jobs as built in M5 block A (2026-11-19)
**Decision:** the queue message is a bare job id; job state is a `jobs` row with a partial unique index allowing one pending job per kind and repository. Workers claim a job with one conditional `UPDATE` and a 10-minute lease, run it in the same transaction that marks it succeeded, retry with full-jitter backoff up to 5 attempts, then mark it dead. A GitHub rate limit defers the job to the reset time without using an attempt. Producers commit before sending; the scheduler re-sends jobs that never started after 5 minutes. Webhooks are checked with HMAC-SHA256 on the raw body. Code sync is incremental by `git diff --name-status --no-renames` from `repos.indexed_commit`; issue sync uses `since`, `state=all`, oldest-first ordering and ETags. The worker's blocking queue wait (2 seconds) stays below redis-py 8's default 5-second socket timeout.
**Why:** at-least-once delivery plus idempotent jobs is the only combination that neither loses nor double-applies work; the database is the one place a uniqueness rule holds across processes; the reference code had to survive real failures found while building it (a lost job on a plain list, a 20-request race, the socket-timeout crash).
**Rejected:** job data in the message (stale on redelivery); check-then-insert deduplication (races); acknowledging before running (loses jobs); time-based watermarks from Atlas's own clock (skew loses updates); Celery or RQ (hide the mechanisms the lessons teach, per D7).

### D25. SeaweedFS replaces MinIO for local object storage (2026-11-19)
**Decision:** the local S3-compatible server in `compose.yml` and CI is SeaweedFS. Atlas talks to it only through the S3 API, so code and lessons are the same against AWS S3 (Part 7).
**Why:** MinIO deleted its community images from Docker Hub in September 2026 and ships the community edition as source code only; its Quay mirror is unreliable and unreachable from this project's build environment. SeaweedFS is Apache-2.0, long maintained, and runs as one container with an S3 gateway.
**Rejected:** building MinIO from source (a toolchain to explain for a stand-in); RustFS (promising, but young); Garage (AGPL-3.0, extra first-start layout step); LocalStack (heavier, changing free-tier terms).
**Supersedes:** "MinIO locally" in the curriculum and architecture docs.

### D24. Testing strategy: coverage reported, contract pinned (2026-11-19)
**Decision:** CI prints coverage (with greenlet-aware measurement) but sets no threshold; a committed snapshot of the OpenAPI paths, methods and status codes is compared on every run; fakes stand in only for external services. Recorded in [06-conventions.md](06-conventions.md) under "Tests".
**Why:** coverage found a real untested security property (tokens in the sign-in redirect), but a threshold rewards tests that run lines without checking them; a route rename broke the web UI's contract while every behaviour test could pass.
**Rejected:** a coverage gate (encourages hollow tests); generated client tests (another toolchain for what one snapshot test covers); automated mutation testing in CI (too slow per commit; done by hand for security rules instead).

### D23. Stable error codes, JSON logs and strict request bodies (2026-11-19)
**Decision:** routes raise one `ApiError` class carrying a status and a stable code; Starlette's own HTTP errors and crashes use the same JSON shape; every request is logged as one JSON line with its request id (a `ContextVar` stamped on each record); request schemas refuse unknown fields. Recorded in [06-conventions.md](06-conventions.md) under "API rules".
**Why:** the depth pass found unknown routes and 405s bypassing the error format, 500s without an `X-Request-ID` header, two different failures sharing one code, logs that couldn't be searched by request id, and unknown fields (such as `"role"`) being silently ignored.
**Rejected:** one exception class per error (shallow classes); RFC 9457 problem details (a better fit for a public API with unknown clients; Atlas's clients are its own); structlog (a dependency for what ~50 lines of standard library do here).

### D22. Depth pass: Part 4 grows to 20 lessons; Part 7 designed in depth (2026-11-18)
**Decision:** lessons start from a reproduced failure, are test-first from 4.5, and security lessons carry out the attack before the defence. Part 4 is renumbered: new 4.5 (testing basics); old 4.8 splits into 4.9 and 4.10; old 4.12 splits into 4.14, 4.15 (observability, new) and 4.16; the rest shift (old 4.13 to 4.17, 4.14 to 4.18, 4.15 to 4.19, 4.16 to 4.20). The curriculum totals 100 lessons. Part 7's lesson specs are fixed in [08-depth-pass.md](08-depth-pass.md) and written in M7. Lesson numbers in D16 and D17 refer to the old numbering (4.13 is now 4.17; 4.8 is now 4.9 and 4.10).
**Why:** the course aims at the depth of the best single-project backend books; Part 4 stated answers before learners met the problem.
**Rejected:** deepening in place without splitting (lessons of three hours); adding deep-dive lessons beside unchanged ones (two styles in one part).

### D21. Migrations live inside the package and start from Part 3's schema (2026-11-18)
**Decision:** Alembic's scripts live in `src/atlas/migrations/`. Revision 0001 is the Part 3 schema, 0002 the Part 4 tables, 0003 indexes; `atlas init-db` runs `upgrade head`. Existing Part 3 databases adopt migrations with `alembic stamp 0001`. Revision ids are renamed to sequential numbers. CI runs upgrade, downgrade, upgrade and `alembic check` on an empty database.
**Why:** the CLI and the Docker image can find the migrations wherever Atlas is installed; learners keep the data they indexed in Part 3; sequential ids read in order.
**Rejected:** a top-level `alembic/` folder (not shipped with the package); one squashed initial migration (would break learners' existing databases).

### D20. GitHub sign-in uses PKCE as well as state, and asks for no scopes (2026-11-18)
**Decision:** the OAuth flow sends an S256 PKCE challenge and a random state, both kept in one short-lived HttpOnly cookie. No `scope` parameter is sent, which grants read-only access to public information.
**Why:** GitHub's documentation strongly recommends PKCE for OAuth apps; no scope is the narrowest grant and keeps the rule that Atlas never writes to GitHub. Refines D17.

### D19. Ready-made web UI is plain HTML, CSS and JavaScript served by the API at /app (2026-11-18)
**Decision:** `web/` holds three static files with no build step, served by FastAPI's `StaticFiles` when `WEB_DIR` is set. Tokens are kept in `sessionStorage`; the page loads no third-party scripts. GitHub sign-in hands tokens to the page in the URL fragment.
**Why:** same origin as the API (no CORS needed locally), nothing to install, and every line is readable by a learner even though the course doesn't teach frontend (D10).
**Rejected:** HttpOnly cookie sessions for the UI (needs CSRF protection, taught later in 7.13).

---

### D18. Learners keep their code in their own `my-atlas` repository (2026-11-17)
**Decision:** each learner creates a separate repository, `my-atlas`, in lesson 1.1. The course repo is cloned only for reading lessons and the reference code.
**Why:** the planned git-ignored `workspace/` folder inside the course repo meant learners could never commit their own work, which defeats Part 0's Git lessons. A repository of their own also becomes their portfolio.
**Supersedes:** the `workspace/` folder in the original M0 plan.

### D17. GitHub sign-in with identity scopes only (2026-11-17)
**Decision:** lesson 4.8 adds "Sign in with GitHub" (OAuth2), refresh tokens and an `admin` role. The OAuth app requests identity scopes only.
**Why:** real products rarely stop at password login, and the learner will meet OAuth everywhere. Identity-only scopes keep the rule that Atlas can never write to GitHub.

### D16. The API becomes async in lesson 4.13 (2026-11-17)
**Decision:** Part 4 builds the API with synchronous SQLAlchemy first, then converts it to async FastAPI with async SQLAlchemy in 4.13. The reference API is async from Checkpoint 4 onward.
**Why:** sync code is easier to learn first; most production FastAPI code is async, and converting a working API shows exactly what changes and why.

### D15. Curriculum expanded from 68 to 96 lessons (2026-11-17)
**Decision:** add operating-system and Linux server basics, more Python practice, a deeper database part (query tuning, concurrency and locking, data patterns, choosing data stores, an unguided design exercise), async APIs, OAuth and roles, API styles, event streams, database operations, a security thread, privacy, incident response, distributed systems, a review-and-practice lesson closing each of Parts 1 to 8, and an unguided capstone.
**Why:** a review against the "zero to production" promise found thin coverage (Python practice, databases, security) and missing topics (OS, async data access, OAuth, event streams, incidents, distributed systems). Guided projects alone create an illusion of competence, so unguided practice is built in.
**Cost:** roughly 40% more lessons.

### D14. Own agent loop on the Messages API, not a hosted agent service (2026-11-17)
**Decision:** Atlas Agents runs its own agent loop and its own sandbox.
**Why:** the provider must be swappable, including local models through Ollama, and building the loop, tools, state machine and sandbox is the core learning goal of Part 8.
**Rejected:** a hosted agent service (less code to own, but ties the project to one provider and hides exactly what the learner needs to understand). Mentioned in lesson 8.1 as the right choice in many real projects.

### D13. Swappable LLM providers behind one small interface (2026-11-17)
**Decision:** `ChatProvider` and `EmbeddingProvider` interfaces. Hosted chat through the official `anthropic` SDK (default model `claude-opus-5-5`, configurable); local chat and default embeddings through Ollama.
**Why:** owner's requirement; free local runs for exercises; hosted quality when needed.
**Rejected:** routing Claude through OpenAI-compatible shims (loses SDK features and typed errors); a large multi-provider framework (hides the concepts being taught).

### D12. The Issue Brief contains no patch (2026-11-17)
**Decision:** the brief explains, locates and reproduces; it never includes code for the fix.
**Why:** PyTorch-Ignite's `AGENTS.md` requires the user to understand the task and forbids agent-authored PR text; GSoC mentors judge the human's understanding. Supersedes an earlier idea of keeping draft fix code locally.

### D11. Target project: PyTorch-Ignite (2026-11-17)
**Decision:** one target, `pytorch/ignite`.
**Why:** its `CONTRIBUTING.md` explicitly allows AI tools and `AGENTS.md` sets clear rules the product can encode; clear `good first issue` label; documented checks. sktime's contribution site could not be read during evaluation, so its policy was unknown.
**Rejected for now:** sktime and ML4SCI (ML4SCI is an umbrella of many repositories). Revisit after Checkpoint 8.

### D10. Ready-made web UI in plain HTML/CSS/JS (2026-11-17)
**Decision:** a small static frontend with no build step, explained but not taught.
**Why:** keeps the course on backend; no Node toolchain; deploys to S3 and CloudFront as plain files.
**Rejected:** teaching frontend (about 4 extra lessons); React (build tooling to explain).

### D9. One product in stages: Atlas, then Atlas Agents (2026-11-17)
**Decision:** one codebase; the agent platform builds on Atlas, and Atlas search is the agents' first tool.
**Why:** avoids building auth, data and deployment twice; gives a genuine reason for a separate worker service.
**Rejected:** two separate projects. Earlier product framings (a document librarian; a research-paper copilot) were replaced by the open-source-contribution focus that serves the owner's GSoC goal.

### D8. Postgres for everything, including vectors (2026-11-17)
**Decision:** Postgres with pgvector and full-text search; tests on real Postgres.
**Why:** one database to learn and operate; hybrid search in one query; transactional consistency between chunks and their vectors.
**Rejected:** a separate vector database; SQLite for tests (no pgvector, different behaviour).

### D7. Queue behind an interface: Redis locally, SQS on AWS (2026-11-17)
**Superseded by D35** (the AWS half; the queue interface stands).
**Decision:** a small `Queue` interface; messages carry ids only; state lives in Postgres.
**Why:** cheap local development, managed queue in production, idempotent and inspectable jobs.
**Rejected:** Celery (a large framework that hides the at-least-once and idempotency lessons).

### D6. Deploy on AWS with Terraform and ECS Fargate (2026-11-17)
**Superseded by D35.**
**Decision:** AWS, everything in Terraform, ECS Fargate, RDS, S3, SQS, CloudFront, Secrets Manager; no NAT gateway; budget alarm first.
**Why:** owner's choice of AWS; Fargate avoids managing servers while still teaching containers; Kubernetes is introduced conceptually only.
**Rejected:** Kubernetes as the deployment target (too much for a truly-zero learner); click-ops.

### D5. Course site built with Quarto, published to GitHub Pages (2026-11-17)
**Decision:** lessons are `.qmd` files in `course/`, rendered by Quarto in CI and published to GitHub Pages. Layout follows the familiar Quarto course style: docked sidebar of all lessons, top navbar, right-hand table of contents, search, light and dark themes.
**Why:** owner wanted a sidebar-of-contents course site; lessons live in git next to the code; free hosting for a public repo.
**Rejected:** a single published HTML page (the earlier 17-chapter tutorial); MkDocs (also fine, but Quarto handles notebooks and diagrams natively).

### D4. Fold the original tutorial into the new course (2026-11-17)
**Decision:** the 17 FastAPI chapters and the `solutions/` reference become Part 4, retargeted to Atlas. Exact past states are preserved by tags `posts-api-v1` and `posts-api-solution-v1`.
**Why:** one storyline, no duplicated lessons, nothing lost.
**Rejected:** keeping the old tutorial as a separate archive (duplicate material that drifts out of date).

### D3. Starting level: truly zero (2026-11-17)
**Decision:** the course starts at "what is a terminal" and "what is a variable".

### D2. Concepts language-agnostic, Python/FastAPI as the vehicle (2026-11-17)

### D1. Repository purpose: zero to production backend for AI engineering (2026-11-17)
**Decision:** the repo becomes "Zero to Production in FastAPI", a full course plus one growing project, instead of a FastAPI learning sandbox.
