"""Text that Atlas didn't write: how to pass it to a model, and to a reader (lesson 8.8).

Issues, code and everything a model says after reading them come from strangers. Nothing here
decides whether a text is dangerous. It makes sure that the text can't pretend to be
something else: the end of a quotation, a heading, a link.
"""

import re


def quoted(tag: str, text: str) -> str:
    """The text between tags, which it can't close itself."""
    inside = re.sub(rf"<(/?\s*{tag})", r"(\1", text, flags=re.IGNORECASE)
    return f"<{tag}>\n{inside}\n</{tag}>"


# Code, which shows as it is; and addresses and @names, which GitHub makes active. An @ inside
# a word belongs to an e-mail address.
CODE_OR_ACTIVE = re.compile(r"(`[^`]+`|(?:\w+://|www\.)[^\s`]+|(?<!\w)@[\w/.-]+)")


def has_address(text: str) -> bool:
    return re.search(r"\w+://|www\.", text) is not None


def plain(text: str) -> str:
    """One line of Markdown that shows the text as it is, without links, images or HTML."""
    shown = []
    for index, part in enumerate(CODE_OR_ACTIVE.split(" ".join(text.split()))):
        is_other_text = index % 2 == 0
        if is_other_text:
            shown.append(re.sub(r"([\\`<&\[\]])", r"\\\1", part))
        else:
            # Nothing is active inside `backticks`.
            shown.append(part if part.startswith("`") else f"`{part}`")
    return "".join(shown)


def fenced(text: str, language: str) -> str:
    """A block of code that the text can't leave, whatever backticks it has."""
    longest = max((len(ticks) for ticks in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{text}\n{fence}"
