"""Add one run's scores to history.csv on the branch eval-history (lesson 6.8).

python3 evals/keep_scores.py REPORT COMMIT REMOTE

CI runs this after an evaluation of main. The job that runs it may write to the repository,
so it uses the standard library only: no downloaded package gets near that permission.
"""

import csv
import json
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

BRANCH = "eval-history"
FILE = "history.csv"
# The scores of main from before the branch existed, read from the job logs.
EARLIER_SCORES = Path(__file__).with_name("history_start.csv")
SCORES = [
    "retrieval.hybrid.recall_at_5",
    "retrieval.hybrid.recall_at_10",
    "retrieval.hybrid.mrr",
    "answers.cites_expected",
    "answers.valid_citations",
    "answers.wrongly_refused",
    "answers.correctly_refused",
    "answers.supported",
]
COLUMNS = ["finished_at", "commit", *SCORES]
ATTEMPTS = 5


def git(folder: Path, *args: str) -> bool:
    return subprocess.run(["git", "-C", str(folder), *args], check=False).returncode == 0


def row_from(report: dict, commit: str) -> dict[str, object]:
    row: dict[str, object] = {
        "finished_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
        "commit": commit[:7],
    }
    for name in SCORES:
        part, *path = name.split(".")
        value = report["scores"][part]
        for key in path:
            value = value[key]
        row[name] = value
    return row


def add(row: dict[str, object], remote: str) -> bool:
    """One attempt. False if another run has pushed since we looked."""
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        git(folder, "init", "--quiet", "--initial-branch", BRANCH)
        git(folder, "config", "user.name", "github-actions[bot]")
        git(folder, "config", "user.email", "github-actions[bot]@users.noreply.github.com")
        history = folder / FILE
        # If this fails because of the network, and not because the branch is new, we start
        # from the earlier scores. The push is then refused, because GitHub has more commits.
        branch_exists = git(folder, "fetch", "--quiet", remote, BRANCH)
        if branch_exists:
            git(folder, "reset", "--quiet", "--hard", "FETCH_HEAD")
        else:
            history.write_text(EARLIER_SCORES.read_text())
        with history.open("a", newline="") as file:
            csv.DictWriter(file, COLUMNS, lineterminator="\n").writerow(row)
        git(folder, "add", FILE)
        git(folder, "commit", "--quiet", "--message", f"chore: Added the scores of {row['commit']}")
        return git(folder, "push", "--quiet", remote, f"HEAD:refs/heads/{BRANCH}")


def main() -> int:
    report_path, commit, remote = sys.argv[1:]
    row = row_from(json.loads(Path(report_path).read_text()), commit)
    for attempt in range(ATTEMPTS):
        if add(row, remote):
            return 0
        time.sleep(attempt)
    print(f"keep_scores: gave up after {ATTEMPTS} attempts", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
