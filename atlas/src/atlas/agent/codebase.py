"""What an agent may look at: one repository's code and documentation (lesson 8.1).

Searching uses the index, which follows the project. Reading uses the snapshot of one commit
(lesson 5.4), the same that the sandbox runs: a run's line numbers stay right while the
project moves on (lesson 8.6). Neither is a disk: a path the model makes up can only miss.
"""

import io
import logging
import re
import tarfile
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session, sessionmaker

from atlas.agent.toolbox import ToolError
from atlas.llm import EmbeddingProvider, LLMError
from atlas.storage import search_chunks

logger = logging.getLogger("atlas.agent")

SEARCH_RESULTS = 8
# About a screenful and a half. The whole conversation is read again at every turn, so a
# long file is paid for many times.
MAX_LINES = 120
TESTS_SHOWN = 5
# What the next phase gets to read of a place: a few lines alone explain nothing.
LINES_AROUND = 20
TEST_LINES = 60


class SearchCodebase(BaseModel):
    """Search the project's code and documentation. Finds places by meaning as well as by
    words, so describe what the code does, or name a function, class or error message.
    Returns places as path:first-last lines, best first."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=2, max_length=200, description="What to look for")


class ReadFile(BaseModel):
    """Read part of one file, with line numbers. Use paths exactly as search_codebase returns
    them. Returns at most 120 lines; ask again for the next part."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        min_length=1, max_length=300, description="For example ignite/engine/engine.py"
    )
    start_line: int = Field(ge=1, description="The first line to read, counting from 1")
    end_line: int = Field(ge=1, description="The last line to read")


class FindTests(BaseModel):
    """List the test files that cover a file of the project, the closest first."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        max_length=300, description="A source file, for example ignite/metrics/accuracy.py"
    )


class FoundCode(BaseModel):
    """Name the one place that the issue is about, after you have read it. This ends the
    search."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(max_length=300, description="For example ignite/engine/engine.py")
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)


@dataclass(frozen=True)
class ProjectFiles:
    """The files of a project at one commit, from its snapshot."""

    archive: bytes

    def read(self, path: str) -> str | None:
        with tarfile.open(fileobj=io.BytesIO(self.archive), mode="r:gz") as files:
            try:
                found = files.extractfile(path)
            except KeyError:
                return None
            # A folder has no content.
            return found.read().decode(errors="replace") if found is not None else None

    def missing(self, pieces: list[str], also_in: str = "") -> list[str]:
        """The pieces of code that are in no file of the project, nor in this text. Spaces and
        line breaks don't matter."""
        wanted = {piece: "".join(piece.split()) for piece in pieces}
        seen = "".join(also_in.split())
        wanted = {piece: code for piece, code in wanted.items() if code not in seen}
        if not wanted:
            return []
        with tarfile.open(fileobj=io.BytesIO(self.archive), mode="r:gz") as files:
            for member in files:
                found = files.extractfile(member)
                if found is None:
                    continue
                text = "".join(found.read().decode(errors="replace").split())
                wanted = {piece: code for piece, code in wanted.items() if code not in text}
        return list(wanted)

    def test_files(self) -> dict[str, str]:
        """Every test file with its text, read in one pass: opening the archive is the slow part."""
        texts = {}
        with tarfile.open(fileobj=io.BytesIO(self.archive), mode="r:gz") as files:
            for member in files:
                folder, _, name = member.name.rpartition("/")
                is_test = name.startswith("test_") and name.endswith(".py")
                if is_test and folder.split("/")[0] == "tests":
                    found = files.extractfile(member)
                    texts[member.name] = found.read().decode(errors="replace") if found else ""
        return texts


@dataclass(frozen=True)
class Codebase:
    session_factory: sessionmaker[Session]
    embedder: EmbeddingProvider
    repo: str
    files: ProjectFiles

    def search(self, wanted: SearchCodebase) -> str:
        try:
            vector = self.embedder.embed([wanted.query], "query")[0]
        except LLMError as error:
            # Words alone still find a lot; an agent halfway through its work shouldn't stop.
            logger.warning("searching without embeddings", extra={"error": str(error)})
            vector = None
        with self.session_factory() as session:
            hits = search_chunks(
                session,
                self.repo,
                wanted.query,
                "hybrid",
                vector,
                model=self.embedder.model,
                limit=SEARCH_RESULTS,
            )
        if not hits:
            return "Nothing found. Try other words, or fewer."
        return "\n".join(
            f"{hit.path}:{hit.start_line}-{hit.end_line} {hit.symbol or ''}\n    {hit.snippet}"
            for hit in hits
        )

    def read(self, wanted: ReadFile) -> str:
        text = self.files.read(wanted.path)
        if text is None:
            raise ToolError(
                f"There is no file {wanted.path}. Use a path that search_codebase returned."
            )
        lines = text.splitlines()
        if wanted.start_line > len(lines):
            raise ToolError(f"{wanted.path} has only {len(lines)} lines.")
        last = min(
            max(wanted.end_line, wanted.start_line),
            wanted.start_line + MAX_LINES - 1,
            len(lines),
        )
        shown = "\n".join(
            f"{number:>5}  {lines[number - 1]}" for number in range(wanted.start_line, last + 1)
        )
        return f"{wanted.path}, lines {wanted.start_line}-{last} of {len(lines)}\n{shown}"

    def found(self, place: FoundCode) -> str:
        """The place with the lines around it, and how the closest test file begins: its
        imports and first tests show how this code is called (lesson 10.6)."""
        around = ReadFile(
            path=place.path,
            start_line=max(1, place.start_line - LINES_AROUND),
            end_line=place.end_line + LINES_AROUND,
        )
        code = self.read(around)
        closest = self.closest_tests(place.path)
        if not closest:
            return code
        test = self.read(ReadFile(path=closest[0][0], start_line=1, end_line=TEST_LINES))
        return f"{code}\n\nHow its tests use it:\n\n{test}"

    def find_tests(self, wanted: FindTests) -> str:
        if self.files.read(wanted.path) is None:
            raise ToolError(
                f"There is no file {wanted.path}. Use a path that search_codebase returned."
            )
        found = self.closest_tests(wanted.path)
        if not found:
            return f"No test file mentions {module_name(wanted.path)}."
        name = module_name(wanted.path)
        return "\n".join(f"{path}, mentions {name} {times} times" for path, times in found)

    def closest_tests(self, path: str) -> list[tuple[str, int]]:
        """Test files that cover a source file, and how often each one names it."""
        folder = path.rpartition("/")[0]
        name = module_name(path)
        # "accuracy" should also find the class Accuracy, but not "inaccuracy".
        word = re.compile(rf"\b{re.escape(name)}\b", re.IGNORECASE)
        found = []
        for test_path, text in self.files.test_files().items():
            mentions = len(word.findall(text))
            has_its_name = test_path.endswith(f"/test_{name}.py")
            is_its_twin = test_path == f"tests/{folder}/test_{name}.py"
            if mentions or has_its_name:
                closeness = (is_its_twin, has_its_name, mentions)
                found.append((closeness, test_path, mentions))
        closest = sorted(found, reverse=True)[:TESTS_SHOWN]
        return [(test_path, mentions) for _, test_path, mentions in closest]


def module_name(path: str) -> str:
    return path.rpartition("/")[2].removesuffix(".py")
