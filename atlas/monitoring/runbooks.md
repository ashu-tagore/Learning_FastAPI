# Runbooks

One section for each alert in `alerts.yml`, with the same name. Written for someone who was asleep two minutes ago: what is broken, what to do, and what not to do. Run the commands in `atlas/`.

**First, always:**

1. Say that you're on it, where the others can see it.
2. Is it getting worse? Stop that first. Understanding comes later.
3. Write down what you do, with the time.
4. No progress after 30 minutes? Get help. That's not a failure, it's the procedure.

A container that runs isn't always one that answers. When its status is `Up`, or `Up (Paused)`, and everything that needs it waits, treat it as broken. A restart cures both: `docker compose restart db-replica`, for example.

If something was deployed in the last hour, go back to the image before it. That's the fix more often than anything below.

## ApiDown

**Users:** nothing works.

1. `docker compose ps -a api` and `docker compose logs --tail 50 api`.
2. Exited: the last lines say why. A missing setting names itself. Start it again with `docker compose --profile app up -d api`.
3. Running but silent: `docker stats --no-stream`. At 100% for minutes, it's overloaded (see RequestsSlow). Otherwise restart it.

## RequestsFailing

**Users:** some or all actions fail. Reading can work while everything else is broken, because lists and searches come from the replica. Don't judge by the start page.

1. `curl -s localhost:8000/ready`. If it says `database_unavailable`, look at `docker compose ps -a db` and `docker compose logs --tail 20 db`.
2. `db` is healthy, and `/ready` still fails: look at what stands between them, `docker compose ps -a pgbouncer`.
3. The log says `No space left on device`: go to BackupsFailing.
4. Users get "The database is busy" (status 503): somebody holds a lock. Lesson 7.4's query shows who: `docker compose exec db psql -U atlas -c "SELECT pid, now() - xact_start AS open_for, pg_blocking_pids(pid) AS waits_for, left(query, 60) FROM pg_stat_activity WHERE state <> 'idle' ORDER BY xact_start"`. End the one everybody waits for with `SELECT pg_terminate_backend(pid)`.
5. The database runs: `docker compose logs api | grep ERROR | tail -3`. All the same error? Then it's one cause. Its `trace_id` opens the trace.

## RequestsSlow

**Users:** everything takes seconds.

1. Atlas dashboard: one slow route, or all of them?
2. All, and `docker stats --no-stream` shows the API at 100%: too many visitors. Start with more `--workers` (lesson 7.12).
3. All, and the API is idle: it's waiting for something. Look for blocked queries (lesson 7.4).
4. One route: open a slow trace of it.

## AnswersFailing

**Users:** questions get no answer. Everything else works.

1. `docker compose ps -a ollama` and `docker compose logs --tail 20 ollama`.
2. Start or restart it. Within a minute, the API tries it again by itself.
3. With a hosted model: check the provider's status page and your quota.

## SearchDegraded

**Users:** search finds words, but not meanings. Few will notice.

Same steps as AnswersFailing. It can wait until morning if answers work.

## AnswersSlow

**Users:** a long wait for the first word.

1. Open a slow trace of `POST /ask`: did reading the prompt take longer, or waiting for a free thread?
2. Many questions at once is normal for a local model. Nothing to repair, but something to plan.

## JobsWaiting

**Users:** everything works, but it's yesterday's: no new issues, no new code, no notifications.

1. `docker compose ps -a worker`. Stopped: `docker compose --profile app up -d worker`.
2. Running: `docker compose logs --tail 20 worker`. The same job failing again and again is about that job. No new lines for minutes means that it hangs: restart it. It finishes what it started, and its jobs are safe.
3. Is Redis there? `docker compose ps -a redis`. After it comes back, the scheduler sends lost jobs again within minutes.
4. No alert, but old data all the same: then no job was *created*. `docker compose ps -a scheduler`.

## EventsWaiting

**Users:** Atlas itself works. Whoever waits for an event, such as an email that a brief is ready, doesn't get it yet. Nothing is lost: the events are rows in the table `outbox`.

1. `docker compose ps -a relay`. Stopped: `docker compose --profile app up -d relay`. It sends everything that waits, oldest first.
2. Running: `docker compose logs --tail 20 relay`. `couldn't publish events` names the reason, usually Redis: `docker compose ps -a redis`.
3. Neither: a second relay may hold the rows. `docker compose exec db psql -U atlas -c "SELECT pid, state, wait_event, query FROM pg_stat_activity WHERE query LIKE '%outbox%'"`.

## ReplicaNotFollowing

**Users:** nothing yet. Lists and searches may show old data.

1. `docker compose ps -a db-replica` and `docker compose logs --tail 20 db-replica`.
2. Stopped: `docker compose --profile app up -d db-replica`. It catches up by itself.
3. The log says `requested WAL segment ... has already been removed`: it was away too long and has to be copied again. Its status is `healthy` all the same. Remove the old copy, and only that, with `docker compose rm --stop --force db-replica` and `docker volume rm atlas_atlas-replica`, then step 2. It makes a new one. To take it out of use meanwhile, stop it. The API reads from the main database.

## BackupsFailing

**Users:** nothing yet. **When the database's own disk is full, it stops, and it won't start again until there is space.** You're in a race.

1. How long have you got? `docker compose exec db df -h /var/lib/postgresql/data /backups` shows the free space on both disks. A busy hour can write a gigabyte.
2. `docker compose logs --tail 20 db`. `No space left on device` means that the backups disk is full.
3. Make that disk bigger. If you can't, copy the oldest folder in `/backups/base` to another machine, check the copy, and only then remove the original. Keep the newest two.
4. Postgres tries again within a minute. Done when this shows a new time: `docker compose exec db psql -U atlas -c "SELECT last_archived_wal, last_archived_time FROM pg_stat_archiver"`.

**The database has already stopped:** starting it again won't help while its disk is full. Make *both* disks bigger, then `docker compose up -d --wait db`. It repairs itself and archives what was waiting. No confirmed change is lost.

**Never delete anything in `pg_wal`,** however big it is and whatever a forum says. Those files aren't logs. They're the newest changes, and without them the database doesn't open again.

## DiskFilling

**Users:** nothing. You have time: use it before it becomes BackupsFailing.

1. What grew? `docker compose exec db du -sh /backups/base /backups/wal`.
2. `docker compose run --rm backup` names the backups that are no longer needed, if there is room for one more. Remove old ones, then the archive that only they needed (lesson 7.6, Stretch).
3. The database's disk instead: `docker compose exec db du -sh /var/lib/postgresql/data/pg_wal`. If that is most of it, something keeps WAL: a failing archive or a replica that is switched off.

## DatabaseUnmonitored

**Users:** nothing, if it comes alone. Together with RequestsFailing, the database itself is down: go there.

1. `docker compose logs --tail 20 postgres-exporter`, then start it again.
2. Until it's back, ReplicaNotFollowing and BackupsFailing can't fire. Look at both by hand.

## RefreshTokenReused

**Users:** one person was signed out everywhere. Atlas has already done what is urgent.

1. Find the time in the API's log: `POST /auth/refresh` with status 401.
2. Once: often a browser with two tabs. Many accounts in an hour: treat it as a leak, and go through "If a secret leaks" in `docs/context/09-threat-model.md`.
