# 10. Personal data

Everything Atlas knows about people, why, and when it goes (lesson 7.11). Update it in the same commit as a change that stores something new about a person. The periods are applied by `atlas/src/atlas/personal_data.py`.

## In the database

| Data | Why it is stored | Until |
|---|---|---|
| Email address, password hash, GitHub id and login | Signing in | The account is deleted |
| Whether to send an email when a brief is ready | The person asked for it | The account is deleted |
| Skills profile, issue scores | Ranking issues for the person | The account is deleted |
| Saved issues, notes, conversations, feedback | The person's own work | They or their account are deleted |
| Agent runs, their steps, Issue Briefs, approvals with explanations | The person's own work, and what the agent did | The account is deleted |
| Model calls (`llm_calls`): who caused them, purpose, size and cost, never text | The usage page and the daily limit | The name goes with the account; size and cost stay, for the bill |
| Notifications, digests | Telling the person what changed | 90 days |
| Refresh tokens (hashes) | Staying signed in, noticing theft | They expire (30 days) |
| Idempotency keys, with a copy of the answer | Safe retries | 1 day |
| Finished jobs (an error text may quote data) | Finding out what went wrong | 30 days |
| Events about runs (`outbox`): number of the run and its status | Telling other services | 7 days after they are published |
| Deleted accounts: number and time only | Deleting them again after a restore | 90 days |
| Authors and texts of public GitHub issues | Shown with the issue | The issue closes on GitHub |

Calls from before migration `0027`, and calls from the command line, name nobody.

## Outside the database

| Place | What it holds | Until |
|---|---|---|
| Event stream in Redis | Ids of users who saved an issue | About 10,000 newer events |
| Event stream of runs in Redis | Numbers of runs and their status | About 10,000 newer events |
| `courier`, its database and logs (9.5) | Numbers of runs, never an address | 30 days after the email |
| Emails sent by `courier` | Address, and the title of the issue | The person's mail provider decides. Locally: Mailpit, until it is stopped |
| Rate limits in Redis | User ids, client addresses, a hash of the email address | At most 15 minutes |
| Logs of the API and Postgres | No email addresses or texts, by design: values and details of errors are hidden | 50 MB per container |
| Base backups and WAL archive | Everything | **30 days, removed by a person.** `backup.sh` lists old backups and deletes nothing |
| Read replica | Everything | Follows the main database within moments |
| The model provider, if it isn't Ollama | Questions, skills profiles, issues and code | The provider's terms |

## A person asks

- **"What do you have on me?"** `GET /users/me/export`.
- **"Delete it."** `POST /users/me/deletion`. The database forgets at once, backups within 30 days. Say so to the person.

## After every restore

Before anyone can use the restored server, copy the list of deletions to it from the newest database you have, and apply it. Lesson 7.11 has the commands.
