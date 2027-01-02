"""Runbooks are read at the worst moment, so a wrong one is found here (lesson 7.13)."""

import re
from pathlib import Path

ATLAS = Path(__file__).parent.parent
ALERTS = (ATLAS / "monitoring" / "alerts.yml").read_text()
RUNBOOKS = (ATLAS / "monitoring" / "runbooks.md").read_text()
COMPOSE = (ATLAS / "compose.yml").read_text()


def test_every_alert_has_a_runbook_and_every_runbook_an_alert() -> None:
    alerts = re.findall(r"- alert: (\w+)", ALERTS)
    sections = re.findall(r"^## (\w+)$", RUNBOOKS, re.MULTILINE)

    assert sorted(sections) == sorted(alerts)


def test_every_alert_says_how_urgent_it_is() -> None:
    severities = re.findall(r"severity: (\w+)", ALERTS.split("groups:")[1])

    assert len(severities) == ALERTS.count("- alert:")
    assert set(severities) == {"page", "ticket"}


def existing_services() -> set[str]:
    services = COMPOSE.split("\nservices:\n")[1].split("\nvolumes:\n")[0]
    return set(re.findall(r"^  ([a-z-]+):$", services, re.MULTILINE))


def test_the_commands_name_services_that_exist() -> None:
    existing = existing_services()
    # In the text around it, a command stands between backticks; in alerts.yml it ends with
    # the line, or with ", then".
    commands = re.findall(r"docker compose [^`\n,]+", RUNBOOKS + ALERTS)
    wanted = (
        r"(?:exec|restart|rm --stop --force|run --rm|ps -a|ps|logs(?: --tail \d+)?"
        r"|up -d(?: --wait)?) ([a-z][a-z-]*)"
    )
    named = [name for command in commands for name in re.findall(wanted, command)]

    assert len(named) >= len(commands), "a command here isn't understood by this test"
    assert set(named) <= existing


def test_the_game_day_can_undo_whatever_it_breaks() -> None:
    script = (ATLAS / "drill" / "gameday.sh").read_text()
    break_it, repair = (
        dict(re.findall(r"(\d)\) docker compose (?:exec -\w|\w+) ([a-z-]+)", part))
        for part in re.findall(r"(?:break_it|repair)\(\) {(.*?)\n}", script, re.DOTALL)
    )
    [faults] = re.findall(r"^FAULTS=(\d+)", script, re.MULTILINE)

    assert len(break_it) == int(faults)
    assert repair == break_it
    assert set(break_it.values()) <= existing_services()
