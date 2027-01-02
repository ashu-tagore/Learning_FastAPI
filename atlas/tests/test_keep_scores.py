"""The scores of main are kept on a branch of their own (lesson 6.8)."""

import csv
import json
import subprocess
import sys
from pathlib import Path

EVALS = Path(__file__).parents[2] / "evals"
SCORES = {
    "retrieval": {"hybrid": {"recall_at_5": 0.64, "recall_at_10": 0.72, "mrr": 0.442}},
    "answers": {
        "cites_expected": 0.52,
        "valid_citations": 1.0,
        "wrongly_refused": 0.0,
        "correctly_refused": 0.6,
        "supported": 1.0,
    },
}


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def keep(tmp_path: Path, commit: str) -> None:
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"scores": SCORES}))
    script = [
        sys.executable,
        str(EVALS / "keep_scores.py"),
        str(report),
        commit,
        str(tmp_path / "remote"),
    ]
    subprocess.run(script, check=True, capture_output=True)


def history(tmp_path: Path) -> list[dict[str, str]]:
    text = git("-C", str(tmp_path / "remote"), "show", "eval-history:history.csv")
    return list(csv.DictReader(text.splitlines()))


def test_each_run_adds_one_row_after_the_earlier_ones(tmp_path: Path) -> None:
    git("init", "--bare", "--quiet", str(tmp_path / "remote"))
    earlier = (EVALS / "history_start.csv").read_text().splitlines()[1:]

    keep(tmp_path, "a" * 40)
    keep(tmp_path, "b" * 40)

    rows = history(tmp_path)
    assert len(rows) == len(earlier) + 2
    assert [row["commit"] for row in rows[-2:]] == ["aaaaaaa", "bbbbbbb"]
    assert rows[-1]["retrieval.hybrid.recall_at_5"] == "0.64"
    assert rows[-1]["answers.cites_expected"] == "0.52"


def test_a_refused_push_is_tried_again(tmp_path: Path) -> None:
    """What happens when another run pushed first."""
    git("init", "--bare", "--quiet", str(tmp_path / "remote"))
    hook = tmp_path / "remote" / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\n[ -e refused-once ] && exit 0\ntouch refused-once\nexit 1\n")
    hook.chmod(0o755)

    keep(tmp_path, "a" * 40)

    assert [row["commit"] for row in history(tmp_path)][-1] == "aaaaaaa"
