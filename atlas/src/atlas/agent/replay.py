"""Would today's tools still answer a saved run as they did? (lesson 10.8)

    result = replay(ctx.phase_for, run)
    for change in result.changes: ...

No model is asked and nothing is saved: the requests are the ones from the run, and only the
answers are new.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace

from atlas.agent.context import SAME_AGAIN
from atlas.agent.loop import was_answered
from atlas.agent.phases import Phase
from atlas.agent.runs import RunState
from atlas.agent.tools import SANDBOX_TOOLS
from atlas.llm import Message


@dataclass(frozen=True)
class Change:
    # The number of the step, as `atlas agent` shows it.
    step: int
    tool: str
    before: Message
    after: Message


@dataclass(frozen=True)
class Replay:
    changes: list[Change]
    compared: int
    skipped: int


def replay(
    phase_for: Callable[[RunState], Phase], run: RunState, with_sandbox: bool = False
) -> Replay:
    changes: list[Change] = []
    compared = skipped = 0
    for position, before in enumerate(run.conversation):
        call = before.answers
        if call is None:
            continue
        # What the tools may do depends on the run so far: how many scripts it has run, and
        # whether one of them showed the problem. So each one gets the run as it was then.
        phase = phase_for(replace(run, conversation=run.conversation[:position]))
        if was_answered(phase.conversation, call):
            is_same = before.content == SAME_AGAIN
            after = replace(before, content=SAME_AGAIN, is_error=True)
        elif call.name in SANDBOX_TOOLS and not with_sandbox:
            skipped += 1
            continue
        else:
            after = phase.toolbox.run(call)
            is_same = (after.content, after.is_error) == (before.content, before.is_error)
        compared += 1
        if not is_same:
            changes.append(Change(position, call.name, before, after))
    return Replay(changes, compared, skipped)
