"""What an agent may look at: one repository's indexed code and documentation (lesson 8.1).

Both tools read Atlas's own index, never a disk: a path the model makes up can only miss.
"""

import logging
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from atlas.agent.toolbox import ToolError
from atlas.llm import EmbeddingProvider, LLMError
from atlas.models import Chunk, Document, Repo
from atlas.storage import search_chunks

logger = logging.getLogger("atlas.agent")

SEARCH_RESULTS = 8
# About a screenful and a half. The whole conversation is read again at every turn, so a
# long file is paid for many times.
MAX_LINES = 120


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


@dataclass(frozen=True)
class Codebase:
    session_factory: sessionmaker[Session]
    embedder: EmbeddingProvider
    repo: str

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
        with self.session_factory() as session:
            document = session.scalar(
                select(Document)
                .join(Document.repo)
                .where(Repo.full_name == self.repo, Document.path == wanted.path)
            )
            if document is None:
                raise ToolError(
                    f"There is no file {wanted.path}. Use a path that search_codebase returned."
                )
            if wanted.start_line > document.line_count:
                raise ToolError(f"{wanted.path} has only {document.line_count} lines.")
            last = min(
                max(wanted.end_line, wanted.start_line),
                wanted.start_line + MAX_LINES - 1,
                document.line_count,
            )
            chunks = session.scalars(
                select(Chunk)
                .where(
                    Chunk.document_id == document.id,
                    Chunk.start_line <= last,
                    Chunk.end_line >= wanted.start_line,
                )
                .order_by(Chunk.start_line)
            ).all()
            line_count = document.line_count

        # Chunks leave out only the blank lines between them (lesson 6.5).
        lines = dict.fromkeys(range(wanted.start_line, last + 1), "")
        for chunk in chunks:
            for number, line in enumerate(chunk.text.split("\n"), start=chunk.start_line):
                if number in lines:
                    lines[number] = line
        text = "\n".join(f"{number:>5}  {line}" for number, line in lines.items())
        return f"{wanted.path}, lines {wanted.start_line}-{last} of {line_count}\n{text}"
