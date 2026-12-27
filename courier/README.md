# Courier

The capstone of the course (lesson 9.5): a small service that sends an email when an Issue Brief waits for its reader.

| Here | What it is |
|---|---|
| [SPEC.md](SPEC.md) | What to build |
| `contract/` | An example of an event and of Atlas's answer. The tests of both sides read these files |
| `acceptance/` | Tests that start *your* program and check the spec from the outside |
| `solution/` | **One solution. Don't open it before yours passes the tests.** |

Build yours in a repository of your own. To test it, Postgres and Redis have to run:

```bash
cd atlas && docker compose up -d --wait db redis
```

```bash
cd courier/acceptance && COURIER_COMMAND="uv run --quiet --project $HOME/code/courier courier" uv run pytest -x
```

`COURIER_COMMAND` is whatever starts your program. Without it, the tests check the solution in this repository, as CI does. With `-n 4` they run side by side, in about half a minute.
