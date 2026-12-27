# Courier: the specification

Courier sends an email when an Issue Brief waits for its reader. It is a service of its own, next to Atlas. This file says **what** it has to do. How is up to you: language, libraries, tables and number of files.

It's finished when the acceptance tests pass. They know your program only from the outside: they start it, kill it, and look at which emails arrive. Lesson 9.5 explains how to work with this.

## What it talks to

```text
Redis stream  -->  courier  -->  mail server
                   |     |
      its own database   Atlas (HTTP)
```

### Events

Atlas publishes to the Redis stream `atlas:events:runs` (lesson 9.3). Each entry has three fields. [contract/event.json](contract/event.json) is an example.

| Field | Meaning |
|---|---|
| `id` | Names the event. A copy of the event has the same `id` |
| `type` | `run.status_changed`. Others may be added at any time |
| `data` | JSON: `run_id` (a number) and `status` (a text) |

An event may arrive more than once. Events of one run arrive in order.

### Atlas

`GET {ATLAS_URL}/internal/runs/{run_id}/recipient` with the header `Authorization: Bearer {ATLAS_TOKEN}`.

| Answer | Meaning |
|---|---|
| 200 | As in [contract/recipient.json](contract/recipient.json). `email` is `null` if nobody is to be told |
| 404 with the code `run_not_found` | The run is gone, for ever. The code is in `error.code` |
| Anything else | Something is wrong, and may be right again later |

### Mail server

SMTP without encryption or a password, as for a mail server on the same machine.

### Settings

Environment variables. The program has no arguments.

| Name | Example |
|---|---|
| `DATABASE_URL` | `postgresql://courier:secret@localhost:5432/courier`. A database for courier alone, empty at the first start |
| `REDIS_URL` | `redis://localhost:6379/0` |
| `ATLAS_URL` | `http://localhost:8000` |
| `ATLAS_TOKEN` | At least 32 characters, the same as Atlas's `COURIER_TOKEN` |
| `APP_URL` | `http://localhost:8000/app/`, the link in the email |
| `SMTP_HOST`, `SMTP_PORT` | `localhost`, `1025` |
| `MAIL_FROM` | `Atlas <atlas@example.com>` |
| `RETRY_SECONDS` | How long to wait before the first repetition, and before taking over what a dead courier left. 60 if missing. The tests use 1 |

## The rules

The tests carry these numbers.

**The email**

1. When a run's status becomes `waiting_approval`, its user gets an email. The subject contains the issue's number and title; the text is plain and contains the repository and `APP_URL`. Events from before courier's first start count too.
2. The title of an issue is written by a stranger. It can't change who gets the email, or add anything to its headers.

**When not to write**

3. No other status sends an email.
4. Atlas is asked just before sending, and has the last word: no email if the run isn't waiting any more, if `email` is `null`, or if the run is gone. A run that is gone isn't asked for again.

**Once**

5. A copy of an event sends nothing, even after a restart. Several couriers may run at the same time, started at the same moment, and still each brief gets one email.

**At least once**

6. If Atlas can't answer, courier tries again later. Only `run_not_found` is final.
7. The same for the mail server. A reply from 500 up is final: give up on this email.
8. An email that fails doesn't hold up the others.
9. An event that can't be understood is ignored, and never stops courier.
10. Courier can be killed at any moment, without a warning. After the next start, no brief is forgotten. If it is killed after handing over an email and before the mail server's answer, the email may go out twice. Then both have the same `Message-ID`.
11. After `SIGTERM`, it stops within ten seconds and exits with 0.

**Privacy**

12. No email address of a user is stored in the database or written to the log.

## Good to have

No test checks these. A reviewer would ask.

- The waiting time grows with each attempt, and after a day courier gives up.
- Old rows are deleted. Which ones may go, and when? (Think of rule 5.)
- While Atlas or the mail server is slow, no database transaction is open (lesson 7.4).
- Redis or the database can be restarted, and courier goes on by itself.

## Not part of it

A web interface, HTML emails, other kinds of messages, encryption to the mail server, templates, a settings page. Atlas has the switch for emails already.
