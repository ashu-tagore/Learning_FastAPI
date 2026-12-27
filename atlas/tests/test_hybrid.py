"""Keyword, semantic and hybrid search, fused by reciprocal rank (lesson 6.6)."""

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, sessionmaker

from atlas import storage
from atlas.api.deps import get_embedder
from atlas.embedding import embed_pending
from atlas.llm import LLMError
from atlas.models import Chunk, Repo
from atlas.storage import reciprocal_rank_fusion, search_chunks
from tests.fake_llm import FakeEmbeddings
from tests.test_api_resources import index_sample


def test_fusion_rewards_agreement_between_rankings() -> None:
    fused = reciprocal_rank_fusion([[1, 2, 3], [3, 1]], k=60)

    # 1: 1/61 + 1/62; 3: 1/63 + 1/61; 2: 1/62 only.
    assert [item for item, _ in fused] == [1, 3, 2]
    assert fused[0][1] == pytest.approx(1 / 61 + 1 / 62)


def embed_sample(session: Session, embedder: FakeEmbeddings) -> None:
    repo_id = session.scalars(select(Repo.id).where(Repo.full_name == "pytorch/ignite")).one()
    factory = sessionmaker(bind=session.connection(), join_transaction_mode="create_savepoint")
    embed_pending(factory, embedder, repo_id)


@pytest.fixture
def embedded(session: Session, sample_repo: Path) -> FakeEmbeddings:
    storage.index_folder(session, "pytorch/ignite", sample_repo)
    embedder = FakeEmbeddings()
    embed_sample(session, embedder)
    return embedder


def paths(hits: list[storage.Hit]) -> list[str]:
    return [hit.path for hit in hits]


def test_semantic_search_finds_chunks_without_the_exact_word(
    session: Session, embedded: FakeEmbeddings
) -> None:
    # The fake embedder only knows shared words: "accuracy" appears in metrics.py's
    # header and text, so the query vector lands nearest to it.
    query = embedded.embed(["accuracy"], "query")[0]

    hits = search_chunks(
        session, "pytorch/ignite", "accuracy", "semantic", query, model="fake-embed"
    )

    assert paths(hits)[0] == "ignite/metrics.py"


def test_semantic_search_ignores_vectors_from_another_model(
    session: Session, embedded: FakeEmbeddings
) -> None:
    session.execute(update(Chunk).values(embedding_model="an-older-model"))
    query = embedded.embed(["accuracy"], "query")[0]

    assert (
        search_chunks(session, "pytorch/ignite", "accuracy", "semantic", query, model="fake-embed")
        == []
    )


def test_hybrid_returns_what_either_ranking_found(
    session: Session, embedded: FakeEmbeddings
) -> None:
    # "STARTED" is a keyword match in engine.py only; "accuracy" is near metrics.py.
    query = embedded.embed(["accuracy"], "query")[0]

    keyword = search_chunks(session, "pytorch/ignite", "STARTED", "keyword")
    hybrid = search_chunks(
        session, "pytorch/ignite", "STARTED", "hybrid", query, model="fake-embed"
    )

    assert paths(keyword) == ["ignite/engine/engine.py"]
    assert {"ignite/engine/engine.py", "ignite/metrics.py"} <= set(paths(hybrid))
    assert all(hit.symbol is not None for hit in hybrid)


# ---------- The API ----------


class DownEmbeddings(FakeEmbeddings):
    def embed(self, texts: list[str], purpose: str) -> list[list[float]]:
        raise LLMError("cannot reach Ollama: [Errno 111] Connection refused")


@pytest.mark.anyio
async def test_the_api_searches_in_each_mode(
    api_app: FastAPI, client: httpx.AsyncClient, async_session: AsyncSession, sample_repo: Path
) -> None:
    embedder = FakeEmbeddings()
    api_app.dependency_overrides[get_embedder] = lambda: embedder
    await index_sample(async_session, sample_repo)
    await async_session.run_sync(lambda sync: embed_sample(sync, embedder))
    await async_session.commit()

    results = {
        mode: await client.get("/search", params={"q": "accuracy", "mode": mode})
        for mode in ("keyword", "semantic", "hybrid")
    }

    assert {mode: r.headers["X-Search-Mode"] for mode, r in results.items()} == {
        "keyword": "keyword",
        "semantic": "semantic",
        "hybrid": "hybrid",
    }
    assert results["semantic"].json()["items"][0]["path"] == "ignite/metrics.py"
    assert results["hybrid"].json()["items"][0]["symbol"] == "accuracy"


@pytest.mark.anyio
async def test_hybrid_falls_back_to_keyword_when_embeddings_are_down(
    api_app: FastAPI, client: httpx.AsyncClient, async_session: AsyncSession, sample_repo: Path
) -> None:
    api_app.dependency_overrides[get_embedder] = lambda: DownEmbeddings()
    await index_sample(async_session, sample_repo)

    response = await client.get("/search", params={"q": "accuracy"})

    assert response.status_code == 200
    assert response.headers["X-Search-Mode"] == "keyword"
    assert response.json()["items"][0]["path"] == "ignite/metrics.py"


def test_semantic_search_returns_as_many_candidates_as_asked(
    session: Session, tmp_path: Path
) -> None:
    # Regression (lesson 6.6): pgvector's HNSW search keeps at most hnsw.ef_search
    # candidates (40 by default), so a request for 50 silently came back with 40.
    for number in range(60):
        source = f"def function_{number}():\n    return {number}\n"
        (tmp_path / f"module_{number}.py").write_text(source)
    storage.index_folder(session, "pytorch/ignite", tmp_path)
    embedder = FakeEmbeddings()
    embed_sample(session, embedder)
    # Words every chunk shares, so the distances differ and the index has a real ranking
    # to walk (with nothing in common, every chunk is equally far and HNSW finds few).
    query = embedder.embed(["def return module"], "query")[0]
    # With only 60 rows Postgres would rather scan and sort; make it use the HNSW index,
    # as it does on a real-sized table.
    session.execute(text("SET LOCAL enable_seqscan = off"))

    ranking = storage.semantic_ranking(session, "pytorch/ignite", query, "fake-embed", None, 50)

    assert len(ranking) == 50


def test_a_neighbour_with_nearer_chunks_does_not_hide_ours(
    session: Session, sample_repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # Regression (lesson 9.2): all repositories share one HNSW index. With the 50 nearest
    # chunks in another repository, the filter left nothing of ours.
    crowded = tmp_path_factory.mktemp("crowded")
    for number in range(200):
        (crowded / f"module_{number}.py").write_text(f"def accuracy_{number}():\n    return 1\n")
    embedder = FakeEmbeddings()
    factory = sessionmaker(bind=session.connection(), join_transaction_mode="create_savepoint")
    for name, folder in (("owner/crowded", crowded), ("pytorch/ignite", sample_repo)):
        storage.index_folder(session, name, folder)
        embed_pending(
            factory, embedder, session.scalars(select(Repo.id).where(Repo.full_name == name)).one()
        )
    query = embedder.embed(["def return module"], "query")[0]
    session.execute(text("SET LOCAL enable_seqscan = off"))
    session.execute(text("SET LOCAL enable_sort = off"))
    # As on a server with pgvector older than 1.0, where this is the default.
    session.execute(text("SET LOCAL hnsw.iterative_scan = off"))

    ranking = storage.semantic_ranking(session, "pytorch/ignite", query, "fake-embed", None, 50)

    assert ranking
