# The database stopped because the backups disk was full

**Date:** 2026-12-27, all times UTC. **Users affected:** everyone who signed up, signed in or saved something, for 4 minutes. **Data lost:** none.

This was a drill (lesson 7.13): the real system with small disks, invented visitors, and days of writes squeezed into minutes. Everything below happened and was recorded.

## Summary

The disk for backups was full. Postgres keeps every change file (WAL) until it has been archived, so the files piled up on its own disk. Seven minutes later that disk was full too, and Postgres shut down. It couldn't start again until both disks were made bigger. Then it repaired itself.

An alert had fired two minutes before the outage. It didn't say that an outage was coming.

## Impact

- Signing up failed from 05:00:57 to 05:05:02: 48 of 149 attempts in the whole recording. `/ready` failed too.
- Lists and searches kept working, from the replica. A look at the site showed nothing wrong.
- All 101 sign-ups that were confirmed are in the database.

## Timeline

| Time | What happened |
|---|---|
| 04:53:36 | A backup fails: `No space left on device`. Nobody is told |
| 04:53:58 | Archiving fails for the first time. `BackupsFailing` is pending |
| 04:58:58 | `BackupsFailing` fires. The database's disk is 76% full. Nobody acts |
| 05:00:57 | The database's disk is full. Postgres stops. **The outage begins** |
| 05:03:42 | `RequestsFailing` fires. The response begins |
| 05:03:45 | The database is started again, and exits at once: it needs 16 MB of free space to start |
| 05:03:49 | Both disks are found full; 625 MB are waiting in `pg_wal` |
| 05:04:59 | Both disks have been made bigger. The database is started |
| 05:05:02 | Users can sign up again. **The outage ends** |
| 05:05:27 | All 36 waiting files are archived |

## Why it happened

- Backups are never removed automatically, on purpose (lesson 7.6). Doing it was a line in a document, not in anyone's calendar.
- Nothing measured free space on any disk.
- The backup used the last space of a disk that the archive needs as well.
- `BackupsFailing` said that "the newest changes can't be restored". That sounds like a problem for tomorrow. It didn't say that the database would stop.

## What went well

- The WAL archive and the replica did their work: no data lost, and reading still possible.
- Nobody deleted anything in `pg_wal`. On a copy of the full disk, we tried it: `PANIC: could not locate a valid checkpoint record`. That database never opened again.

## What went badly

- The failed backup at 04:53:36 was the first sign, and it was invisible.
- From the first failing user to the first alert about users, 2 minutes and 45 seconds passed.

## Where we were lucky

- The replica was running. Without it, reading would have failed as well.

## Actions

| Action | Status |
|---|---|
| Alert `DiskFilling` at 20% free space, for both disks | Done |
| `BackupsFailing` says what comes next, and is marked as urgent | Done |
| `backup.sh` refuses to start when it would take the archive's last space | Done |
| A runbook for every alert, checked by a test | Done |
| An alert when the last good backup is too old | Open: exercise of lesson 7.13 |
