# 09. Threat model

What could go wrong with Atlas on purpose, and what stops it (lesson 7.10). Update it in the same commit as a change that adds an entry point, a secret, or something Atlas reads from outside.

## What is worth protecting

| Asset | If it's lost |
|---|---|
| `SECRET_KEY` | Anyone can sign in as anyone, administrators included |
| Database password, S3 keys, GitHub token, LLM key | Data read or destroyed; quota or money spent |
| Accounts: email addresses, password hashes, notes, questions | Harm to users; what is stored and until when: [10-personal-data.md](10-personal-data.md) |
| The published course site and this repository | Learners run code that isn't ours |

## Where trust ends, and what stops an attack

| Entry point | Who controls it | Threat | Answer | Test |
|---|---|---|---|---|
| API requests | Anyone | Injection, reading others' data, forged tokens | Placeholders (3.8), ownership checks (4.11), pinned algorithm (4.8) | `test_api_*.py` |
| Login | Anyone | Guessing passwords | Argon2; 20 requests a minute per address, 10 logins per account in 15 minutes | `test_security.py` |
| Headers that name an address, behind a proxy | Anyone | Getting around limits per address | Only the header the platform overwrites is believed (7.14); `atlas check-site` tries the others. Behind our own balancer (9.2), nginx overwrites the header, and the processes that believe it have no port of their own | `test_deployed.py` |
| Webhook | Anyone | Pretending to be GitHub | HMAC signature (5.2) | `test_api_jobs.py` |
| Files of a tracked repository | Its contributors | Links to files on the worker | Links are never followed; the worker has no signing key | `test_security.py` |
| Repository name | An administrator | A path outside the clones folder | The `RepoFullName` type | `test_security.py` |
| Issue and repository text, in prompts | Its authors | Prompt injection | Assume it works: no tool writes anywhere outside, and none sees a secret; a run can't end before it has looked; no web addresses in what it writes (8.8). Tags in prompts help a little | `test_agent_security.py`, `test_untrusted.py` |
| `atlas mcp`, tool calls | An MCP client on the same computer | Reading files outside the index | Arguments checked; reads the index, never a disk; read-only tools | 8.2 |
| Scripts a model wrote, in the sandbox | Indirectly, authors of issues and code | Stealing secrets, attacking the network, using up the machine | A new container per script: no network, no secrets, read-only, not root, limits on memory, processes and time | `test_sandbox.py` |
| Scripts by the model, and the project's own code | Indirectly, the above | Taking over the worker | A container per script: no network, no root, no secrets, read-only, limits on memory, processes and time (8.4) | `test_sandbox.py` |
| Issue Briefs | Indirectly, the above | Links, images or commands that harm the reader | Neutralised Markdown; links and commands come from Atlas (8.8) | `test_agent_security.py` |
| History of a run | Anyone with SQL access as Atlas | Hiding what the agent did | Append-only by trigger (8.8) | `test_agent_security.py` |
| `/internal/...` (9.5) | Our own services; anyone who reaches the API can try | Collecting email addresses | A token of its own, compared in constant time; an address only for a waiting brief of a person who wants email; nginx doesn't pass `/internal/` on | `test_internal.py` |
| Model output, in the browser | Indirectly, the above | A script that steals tokens | Text nodes only (6.7), and a content security policy | `test_security.py` |
| Packages, images, actions | Their maintainers | Malicious or vulnerable versions | Lock file with hashes, pip-audit, Trivy, actions pinned by commit, read-only CI token | CI |

## Accepted for now

- **Atlas doesn't check that an email address belongs to the person** (9.5). Somebody could sign up with a stranger's address and switch emails on. The stranger would get mail about briefs, with an issue's title in it. Before sending to real mail servers: confirm the address first.
- **`courier` speaks to the mail server without encryption.** The mail server is a test inbox on the same machine.

- **The agent worker has Docker's socket**, which equals root on the machine (8.4). It takes no requests, and scripts never see the socket. Stronger: rootless Docker, or a machine of its own for sandboxes.
- **Sandboxes share the host's kernel.** A kernel bug could be a way out. Before running code for strangers as a service: gVisor or a virtual machine per script.
- **The database role is a superuser.** SQL injection would reach the whole server. Lesson 7.10's exercise creates a role with less.
- **A tracked repository can be huge** and fill the worker's disk. Only administrators add repositories.
- **An attacker can use up an account's logins** and keep its owner out for up to 15 minutes. People already signed in, and GitHub sign-in, aren't affected.
- **The login limit fails open** when Redis is down (5.5). Argon2 still makes each guess slow.
- **`/metrics` is readable by anyone who reaches the API** (7.8), unless `SERVE_METRICS=false`, as on the public host (7.14).
- **A stolen access token can delete an account that signs in with GitHub**, since there is no password to ask for (7.11). It lives for 15 minutes.
- **Compose services are pinned by tag**, not by hash. They run on a laptop with invented data.

- **The agent worker may use Docker's socket**, which makes it root on its machine (8.4). It has no open port, and the sandboxes don't get the socket. In production it belongs on a machine of its own.
- **An issue can raise its own fit score** with a small model (8.8). The person sees a wrong order in a list.
- **Whoever owns the tables can remove the trigger** that keeps the history.

## If a secret leaks

Deleting it from the code or the history is not enough: assume it was copied. **Change it, then clean up.**

| Secret | How to change it | What users notice |
|---|---|---|
| `SECRET_KEY` | New value from `openssl rand -hex 32`, restart the API | Nothing: clients refresh by themselves |
| Database password | `ALTER ROLE atlas PASSWORD '...'`, then the services' settings, `pgbouncer-users.txt` included; for the public site, the GitHub secret and Render's setting | A short restart |
| Render deploy hook | *Regenerate hook* in the service's settings, then the GitHub secret | Nothing |
| GitHub token, webhook and OAuth secrets | A new one on GitHub, restart, delete the old one | Nothing |
| `COURIER_TOKEN` | New value from `openssl rand -hex 32` for the API and for `courier`, restart both | Emails wait until both have it; none is lost |
| LLM key, S3 keys | A new one at the provider, restart, delete the old one | Nothing |

Then look at the logs for its use since the leak. If the attacker could read the database, users have to be told.
