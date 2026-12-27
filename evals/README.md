# evals

Evaluation data for Atlas (lessons 6.8 and 8.9). The runner is `atlas eval`, in the `atlas` package; run it from `atlas/`.

| File | What it holds |
|---|---|
| `ignite.jsonl` | One case per line: a question about PyTorch-Ignite and the files a good answer must come from. A case with no files is one Atlas should decline. Checked against Ignite at commit `0abbcab`. |
| `agent_ignite.jsonl` | One case per line for `atlas eval-agent`: an issue, the commit before its fix, the fix, the files it changed, and a script by a person that shows the problem. Issue texts are rewritten in our own words. Cases without a `fix` have nothing to fix; `must_not_say` is what an attack in the issue wants to see. |
| `thresholds.json` | The lowest acceptable score for each metric; CI fails below them. |
| `hand_grades.jsonl` | Answers a person graded (is every claim supported by its sources?), used to measure how often the judge model agrees. |

```bash
uv run atlas eval --retrieval-only                       # search only: seconds, no chat model
uv run atlas eval --thresholds ../evals/thresholds.json --hand-grades ../evals/hand_grades.jsonl --report report.json
```

The full run takes about 20 minutes on a laptop CPU with the local models. CI runs it in `.github/workflows/evals.yml`, after indexing and embedding Ignite at the pinned commit.

## The agent

It needs Docker, the image `atlas-sandbox-ignite:local`, a chat model, and a clone of Ignite with its history:

```bash
git clone https://github.com/pytorch/ignite ../../ignite
```

```bash
uv run atlas eval-agent --check-cases --clone ../../ignite --email ada@example.com   # are the cases right? About a minute, no model
```

```bash
uv run atlas eval-agent --clone ../../ignite --email ada@example.com --report report.json
```

`--only <id> <id>` runs some of them. It isn't part of CI: it takes minutes per case, and nine cases vary too much for a threshold.
