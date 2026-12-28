"""What the model reads of a run so far (lesson 10.5).

    messages = what_to_read(state.conversation)

The saved steps stay complete: they are the record of what happened. The model gets a view of
them, made anew for every request, without what would only lead it round in a circle.
"""

from atlas.llm import Message, user

SAME_AGAIN = """You did exactly this before, and the answer above would be the same. Read it
again, then change something."""

STUCK = """You have asked for exactly the same {tool} {times} times since it was answered. The
answer above is all there is, and asking again won't change it. Do something different now:
{ways_out}"""

WAYS_OUT = {
    "run_in_sandbox": """- send a really different script: another input, another call or check;
- or read the code again where the last answer points, with read_file;
- or, if the scripts show that the described problem doesn't happen, finish with
  report_not_actionable.""",
}
OTHER_WAYS_OUT = """- take the next step with what you know: read another file, or run a script;
- or finish with submit_brief or report_not_actionable."""


def what_to_read(conversation: list[Message]) -> list[Message]:
    """The conversation without repeated requests, and with a way out if the last ones were.

    A model that reads its own repetition continues it. Taking it out isn't enough, though:
    that would leave the very prompt which led to the repetition. So the end says something
    new each time.
    """
    # Claude's thinking blocks are signed for the exact history they were written in, so a
    # changed one is refused. Its history only ever grows; the prompt cache makes that cheap.
    is_bound_to_its_history = any(message.provider_content for message in conversation)
    if is_bound_to_its_history:
        return conversation

    kept: list[Message] = []
    # The requests at the very end that got nothing new.
    repeated: list[Message] = []
    for exchange in exchanges(conversation):
        if is_repetition(exchange):
            repeated += exchange[1:]
        else:
            kept += exchange
            repeated = []
    if repeated:
        kept.append(user(way_out(repeated)))
    return kept


def exchanges(conversation: list[Message]) -> list[list[Message]]:
    """The conversation in pieces that belong together: a message and the results it got."""
    pieces: list[list[Message]] = []
    for message in conversation:
        if message.answers is None:
            pieces.append([message])
        else:
            pieces[-1].append(message)
    return pieces


def is_repetition(exchange: list[Message]) -> bool:
    results = exchange[1:]
    return bool(results) and all(result.content == SAME_AGAIN for result in results)


def way_out(repeated: list[Message]) -> str:
    last = repeated[-1].answers
    assert last is not None  # a repetition is made of tool results
    ways_out = WAYS_OUT.get(last.name, OTHER_WAYS_OUT)
    return STUCK.format(tool=last.name, times=len(repeated), ways_out=ways_out)
