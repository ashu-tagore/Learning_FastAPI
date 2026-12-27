"""What an agent may look at: search the index, read the snapshot (lesson 8.1)."""

import gzip
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from atlas.agent.codebase import MAX_LINES, Codebase, ProjectFiles, ReadFile, SearchCodebase
from atlas.agent.toolbox import ToolError
from atlas.models import Document, Repo
from atlas.sandbox import as_tar
from atlas.storage import read_document
from tests.fake_llm import FakeEmbeddings


@pytest.fixture
def codebase(session: Session, tmp_path: Path) -> Codebase:
    """A repository with one file, in the test's own transaction."""
    lines = ["class Engine:", "    def run(self):", "        self.fire_event(Events.STARTED)", ""]
    lines += ["", "def stop():", "    return None"] + [f"x{n} = {n}" for n in range(200)]
    (tmp_path / "engine.py").write_text("\n".join(lines))
    repo = Repo(full_name="pytorch/ignite")
    document = read_document(repo, tmp_path, tmp_path / "engine.py")
    assert isinstance(document, Document)
    session.add(document)
    session.commit()
    factory = sessionmaker(bind=session.connection(), join_transaction_mode="create_savepoint")
    files = ProjectFiles(gzip.compress(as_tar({"engine.py": "\n".join(lines)})))
    return Codebase(factory, FakeEmbeddings(), "pytorch/ignite", files)


def test_search_returns_places_that_read_file_understands(codebase: Codebase) -> None:
    found = codebase.search(SearchCodebase(query="fire_event"))
    assert found.startswith("engine.py:")

    assert codebase.search(SearchCodebase(query="kubernetes")).startswith("Nothing found")


def test_a_file_is_read_with_its_line_numbers(codebase: Codebase) -> None:
    text = codebase.read(ReadFile(path="engine.py", start_line=3, end_line=6))

    assert text.splitlines() == [
        "engine.py, lines 3-6 of 207",
        "    3          self.fire_event(Events.STARTED)",
        "    4  ",
        "    5  ",
        "    6  def stop():",
    ]


def test_a_long_read_is_cut_and_a_wrong_path_says_what_to_do(codebase: Codebase) -> None:
    everything = codebase.read(ReadFile(path="engine.py", start_line=1, end_line=5000))
    assert len(everything.splitlines()) == MAX_LINES + 1

    with pytest.raises(ToolError, match="no file ../.env"):
        codebase.read(ReadFile(path="../.env", start_line=1, end_line=9))
    with pytest.raises(ToolError, match="only 207 lines"):
        codebase.read(ReadFile(path="engine.py", start_line=900, end_line=950))
