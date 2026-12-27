# Project context

These documents are the single source of truth for what this repository is, what it builds, and how the work is done. Read them before changing anything. They are written for two readers: humans joining the project, and AI assistants working in it.

| Doc | Answers |
|---|---|
| [01-vision.md](01-vision.md) | Why does this repo exist? Who is it for? What does "done" look like? |
| [02-product.md](02-product.md) | What are Atlas and Atlas Agents, feature by feature? What is an Issue Brief? |
| [03-architecture.md](03-architecture.md) | How is the system built? Components, data model, the local stack and production. |
| [04-curriculum.md](04-curriculum.md) | Which lessons exist, in what order, and what each one adds to the project? |
| [05-roadmap.md](05-roadmap.md) | In what order is the work done, and what is the status of each milestone? |
| [06-conventions.md](06-conventions.md) | How do we write code, lessons, tests and commits? |
| [07-decisions.md](07-decisions.md) | Which decisions were made, why, and what was rejected? |
| [08-depth-pass.md](08-depth-pass.md) | How Parts 4 and 7 get deeper: lesson template additions, Part 4 restructure, Part 7 design. |
| [09-threat-model.md](09-threat-model.md) | What could be attacked, what stops it, which risks are accepted, and how is each secret changed? |
| [10-personal-data.md](10-personal-data.md) | What does Atlas know about people, why, and until when? |

Proposals for larger changes are in [docs/design/](../design/). Two more, for when something breaks: [the runbooks](../../atlas/monitoring/runbooks.md), one section per alert, and [the postmortems](../postmortems/), one per incident.

## Rules for keeping these docs useful

- When a decision changes, update the doc **and** add an entry to `07-decisions.md`. Never silently rewrite history.
- When a milestone changes status, update the table in `05-roadmap.md` in the same commit.
- Keep them short. If a section grows past a screen, it probably belongs in a lesson instead.
