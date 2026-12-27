"""What SPEC.md promises, checked from the outside. The numbers are the spec's rules."""

import random
import signal
import time
from typing import Any

import pytest

from world import APP_URL, EVENT, RECIPIENT, RETRY_SECONDS, World, error, wait_until

# ---------- The email ----------


def test_1_a_ready_brief_becomes_an_email(world: World) -> None:
    world.start()
    world.brief_is_ready(7)

    world.wait_for_mail(7)

    [mail] = world.mail.mails
    assert mail.to == ["user7@example.com"]
    assert mail.message["To"] == "user7@example.com"
    assert "atlas@example.com" in mail.message["From"]
    assert mail.message["Message-ID"]
    assert "3859" in mail.message["Subject"]
    assert "EarlyStopping ignores min_delta" in mail.message["Subject"]
    body = mail.message.get_body(("plain",))
    assert body is not None
    assert APP_URL in body.get_content()
    assert "pytorch/ignite" in body.get_content()


def test_1_events_from_before_the_first_start_count_too(world: World) -> None:
    world.brief_is_ready(7)

    world.start()

    world.wait_for_mail(7)


@pytest.mark.parametrize("end_of_line", ["\r\n", "\n", "\r"])
def test_2_a_title_cannot_add_a_receiver(world: World, end_of_line: str) -> None:
    """Strangers write the titles of issues."""
    world.start()
    world.brief_is_ready(7, issue_title=f"Crash{end_of_line}Bcc: thief@example.com")

    world.wait_for_mail(7)

    [mail] = world.mail.mails
    assert mail.to == ["user7@example.com"]
    assert mail.message["Bcc"] is None
    assert "Crash" in mail.message["Subject"]


# ---------- When not to write ----------


def test_3_only_a_waiting_brief_is_worth_an_email(world: World) -> None:
    world.start()
    world.brief_is_ready(1)
    world.wait_for_mail(1)
    for status in ("queued", "paused", "cancelled", "failed", "done", "rejected"):
        world.publish(1, status)
    world.brief_is_ready(2)

    world.wait_for_mail(2)
    world.let_it_work()

    assert world.mail.run_ids() == [1, 2]


def test_4_atlas_has_the_last_word(world: World) -> None:
    """Already read, not wanted, or gone with its account."""
    world.start()
    world.brief_is_ready(1, status="done", email=None)
    world.brief_is_ready(2, email=None)
    world.publish(3)  # Atlas knows nothing of run 3
    world.brief_is_ready(4)

    world.wait_for_mail(4)
    world.let_it_work()

    assert world.mail.run_ids() == [4]
    assert world.atlas.asked.count(3) == 1, "a run that is gone won't come back: don't ask again"


# ---------- Once ----------


def test_5_a_copy_of_an_event_sends_nothing(world: World) -> None:
    process = world.start()
    key = world.brief_is_ready(7)
    world.publish(7, key=key)
    world.wait_for_mail(7)
    world.publish(7, key=key)
    world.let_it_work()
    world.kill(process)
    world.start()
    world.publish(7, key=key)
    world.brief_is_ready(8)

    world.wait_for_mail(8)
    world.let_it_work()

    assert world.mail.run_ids() == [7, 8]


def test_5_two_couriers_share_the_work(world: World) -> None:
    """Started at the same moment, on an empty database."""
    world.make_new_tables_slow()
    world.mail.seconds_per_mail = 0.2  # time for the other one to take the same brief
    world.start()
    world.start()
    for run_id in range(30):
        world.brief_is_ready(run_id)

    world.wait_for_mail(*range(30))
    world.let_it_work()

    assert sorted(world.mail.run_ids()) == list(range(30))
    assert all(process.poll() is None for process in world.processes), world.output()


# ---------- At least once ----------


def test_6_atlas_is_away_for_a_moment(world: World) -> None:
    world.atlas.instead = [(500, error("internal_error")), (503, "restarting")]
    world.start()
    world.brief_is_ready(7)

    world.wait_for_mail(7)


def test_6_not_every_404_means_that_the_run_is_gone(world: World) -> None:
    """A wrong address, or a proxy in between. Only the code says that the run is gone."""
    world.atlas.instead = [(404, error("not_found")), (404, "nginx"), (401, error("not_a_service"))]
    world.start()
    world.brief_is_ready(7)

    world.wait_for_mail(7)


def test_7_the_mail_server_is_busy(world: World) -> None:
    world.mail.instead = ["451 Try again later"] * 2
    world.start()
    world.brief_is_ready(7)

    world.wait_for_mail(7)


def test_7_an_address_that_is_refused_for_good_is_given_up(world: World) -> None:
    world.mail.instead = ["550 No such person"]
    world.start()
    world.brief_is_ready(7)
    wait_until(lambda: world.mail.attempts == 1, "a first attempt")
    world.brief_is_ready(8)

    world.wait_for_mail(8)
    world.let_it_work()

    assert world.mail.run_ids() == [8]


@pytest.mark.parametrize(
    "answer",
    [
        {"unexpected": "answer"},
        ["a list"],
        RECIPIENT | {"issue_title": None},
        RECIPIENT | {"email": "two\nlines@example.com"},
    ],
)
def test_8_one_email_that_fails_holds_up_no_other(world: World, answer: Any) -> None:
    world.start()
    world.brief_is_ready(1)
    world.atlas.recipients[1] = answer
    world.brief_is_ready(2)
    world.wait_for_mail(2)

    world.brief_is_ready(3)

    world.wait_for_mail(3)


def test_9_nonsense_in_the_stream_does_no_harm(world: World) -> None:
    process = world.start()
    world.publish_raw({"hello": "world"})
    world.publish_raw(EVENT | {"id": "a", "data": "not json"})
    world.publish_raw(EVENT | {"id": "b", "data": "[]"})
    world.publish_raw(EVENT | {"id": "c", "data": '{"run_id": "; DROP", "status": "done"}'})
    world.publish_raw(EVENT | {"id": "d", "type": "run.renamed"})
    too_big = '{"run_id": 99999999999999999999999, "status": "waiting_approval"}'
    world.publish_raw(EVENT | {"id": "e", "data": too_big})
    world.publish_raw(EVENT | {"id": "f\0"})
    world.publish_raw({b"id": b"\xff\xfe", b"type": b"\xff"})
    world.brief_is_ready(7)
    world.wait_for_mail(7)

    world.kill(process)
    world.start()
    world.brief_is_ready(8)

    world.wait_for_mail(8)
    assert world.mail.run_ids() == [7, 8]


# ---------- Killed ----------


def test_10_killed_while_it_stores_an_event(world: World) -> None:
    """It has the event from Redis, and nobody else does."""
    process = world.start()
    world.brief_is_ready(1)
    world.wait_for_mail(1)
    with world.slow_inserts():
        world.brief_is_ready(2)
        time.sleep(1.5)
        world.kill(process)
    world.start()

    world.wait_for_mail(2)


def test_10_killed_while_atlas_answers(world: World) -> None:
    world.atlas.hangs.set()
    process = world.start()
    world.brief_is_ready(7)
    wait_until(lambda: world.atlas.asked, "a question to Atlas")

    world.kill(process)
    world.atlas.hangs.clear()
    world.start()

    world.wait_for_mail(7)


def test_10_killed_before_the_mail_server_says_thanks(world: World) -> None:
    """Nobody can know whether the email went out. Twice is better than never, and both
    copies have the same Message-ID, so that a mail program can tell."""
    world.mail.hangs.set()
    process = world.start()
    world.brief_is_ready(7)
    world.wait_for_mail(7)

    world.kill(process)
    world.mail.hangs.clear()
    world.start()

    wait_until(lambda: len(world.mail.mails) == 2, "the email a second time")
    world.let_it_work()
    first, second = world.mail.mails
    assert first.message["Message-ID"] == second.message["Message-ID"]


def test_10_killed_again_and_again(world: World) -> None:
    """Whatever it was doing at that moment, no brief is forgotten."""
    random.seed(9)
    for run_id in range(60):
        world.brief_is_ready(run_id)
    for _ in range(8):
        already = len(world.mail.mails)
        process = world.start()
        wait_until(
            lambda already=already: len(world.mail.mails) > already or done(world),  # type: ignore[misc]
            "progress after a restart",
        )
        time.sleep(random.uniform(0, 0.03))
        world.kill(process)
    world.start()

    world.wait_for_mail(*range(60))


def done(world: World) -> bool:
    return set(world.mail.run_ids()) == set(range(60))


def test_11_it_stops_when_asked(world: World) -> None:
    process = world.start()
    world.brief_is_ready(7)
    world.wait_for_mail(7)

    process.send_signal(signal.SIGTERM)

    assert process.wait(timeout=10) == 0, world.output()


# ---------- Privacy ----------


def test_12_it_keeps_no_address(world: World) -> None:
    """Neither in its tables nor in its log, whatever happens."""
    world.mail.instead = ["451 Try again later, user7@example.com", "550 user8@example.com unknown"]
    world.start()
    world.brief_is_ready(7)
    wait_until(lambda: world.mail.attempts >= 1, "a first attempt")
    world.brief_is_ready(8)
    world.brief_is_ready(9)
    world.wait_for_mail(9)
    time.sleep(2 * RETRY_SECONDS)

    for place in (world.everything_stored(), world.output()):
        assert "@example.com" not in place.replace("atlas@example.com", "")
