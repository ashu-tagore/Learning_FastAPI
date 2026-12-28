"""What the model reads of a run: repetitions left out, everything else kept (lesson 10.5)."""

from atlas.agent.context import SAME_AGAIN, what_to_read
from atlas.llm import Message, ToolCall, tool_result, user

TASK = user("Investigate issue #7.")


def asked(tool: str, answer: str, script: str = "print(1)") -> list[Message]:
    call = ToolCall("1", tool, {"code": script})
    return [Message("assistant", "", tool_calls=(call,)), tool_result(call, answer)]


FAILED = asked("run_in_sandbox", "NOT reproduced")
AGAIN = asked("run_in_sandbox", SAME_AGAIN)


def test_a_conversation_without_repetitions_is_read_as_it_is() -> None:
    conversation = [TASK, *asked("read_file", "1 import torch"), *FAILED]
    assert what_to_read(conversation) == conversation


def test_repetitions_at_the_end_become_one_message_that_shows_a_way_out() -> None:
    *kept, last = what_to_read([TASK, *FAILED, *AGAIN, *AGAIN])

    assert kept == [TASK, *FAILED]
    assert last.role == "user"
    assert "the same run_in_sandbox 2 times" in last.content
    assert "really different script" in last.content and "report_not_actionable" in last.content


def test_the_end_is_never_the_same_twice() -> None:
    """The same prompt would get the same reply again."""
    prompts = [what_to_read([TASK, *FAILED, *AGAIN * times]) for times in range(4)]
    ends = {prompt[-1].content for prompt in prompts}
    assert len(ends) == 4


def test_a_repetition_that_is_over_leaves_no_trace() -> None:
    fresh = asked("run_in_sandbox", "FAILS AS DESCRIBED", script="assert False")
    assert what_to_read([TASK, *FAILED, *AGAIN, *fresh]) == [TASK, *FAILED, *fresh]


def test_only_the_end_of_the_prompt_ever_changes() -> None:
    """Both providers keep the beginning they have already read, as long as it is the same."""
    fresh = asked("run_in_sandbox", "FAILS AS DESCRIBED", script="assert False")
    conversation = [TASK, *FAILED, *AGAIN, *AGAIN, *fresh, *AGAIN]
    before: list[Message] = []
    for turn in range(1, len(conversation) + 1, 2):
        prompt = what_to_read(conversation[:turn])
        assert prompt[: len(before)] == before
        has_a_note = prompt[-1].role == "user" and len(prompt) > 1
        before = prompt[:-1] if has_a_note else prompt


def test_a_reply_that_also_asks_for_something_new_is_kept() -> None:
    old, new = ToolCall("1", "look", {"box": "red"}), ToolCall("2", "look", {"box": "blue"})
    both = [
        Message("assistant", "", tool_calls=(old, new)),
        tool_result(old, SAME_AGAIN, is_error=True),
        tool_result(new, "blue is empty"),
    ]
    assert what_to_read([TASK, *both]) == [TASK, *both]


def test_a_history_with_signed_thinking_is_never_changed() -> None:
    """Claude's API refuses thinking blocks in a history other than their own."""
    call = ToolCall("1", "look", {"box": "red"})
    signed = Message("assistant", "", tool_calls=(call,), provider_content=[{"type": "thinking"}])
    conversation = [TASK, signed, tool_result(call, "empty"), signed, tool_result(call, SAME_AGAIN)]
    assert what_to_read(conversation) == conversation
