# ========= Copyright 2025-2026 @ Eigent.ai All Rights Reserved. =========
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
# ========= Copyright 2025-2026 @ Eigent.ai All Rights Reserved. =========
"""Behaviour of the semantic knowledge index.

Embeddings are stubbed so the suite never calls a provider: these tests cover
chunking, incremental ingestion, removal, unreadable files and the degradation
path, not retrieval quality.
"""

from types import SimpleNamespace

import pytest

from app.agent.prompt import KNOWLEDGE_SEARCH_GUIDANCE, KNOWLEDGE_SYS_PROMPT
from app.agent.toolkit.knowledge_search_toolkit import KnowledgeSearchToolkit
from app.utils import knowledge_index
from app.utils.knowledge_index import KnowledgeIndex, chunk_text


class FakeEmbedding:
    """Character-bucket embedding: deterministic, offline, and good enough."""

    model_type = "fake-embedded"
    url = ""

    def __init__(self, dim: int = 16) -> None:
        self._dim = dim

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self._dim
        for char in text:
            vector[ord(char) % self._dim] += 1.0
        norm = sum(value * value for value in vector) ** 0.5 or 1.0
        return [value / norm for value in vector]

    def embed(self, obj, **kwargs):
        return self._vector(obj)

    def embed_list(self, objs, **kwargs):
        return [self._vector(obj) for obj in objs]


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "knowledge"
    (root / "hr").mkdir(parents=True)
    (root / "hr" / "内推制度.md").write_text(
        "# 内推\n员工可以推荐候选人，推荐成功有奖励。\n", encoding="utf-8"
    )
    (root / "考勤.md").write_text("# 考勤\n每天九点上班。\n", encoding="utf-8")
    return root


def _index(library, tmp_path) -> KnowledgeIndex:
    return KnowledgeIndex(
        library,
        FakeEmbedding(),
        storage_root=tmp_path / "rag",
        cache_root=tmp_path / "cache",
    )


def test_chunk_text_keeps_paragraphs_and_adds_overlap():
    text = "\n".join(f"第{i}段内容" for i in range(40))

    chunks = chunk_text(text, size=60, overlap=10)

    assert len(chunks) > 1
    assert all(len(chunk) <= 90 for chunk in chunks)
    # Overlap carries the tail of one chunk into the next.
    assert chunks[1].startswith(chunks[0][-10:][:5])


def test_chunk_text_hard_splits_text_without_punctuation():
    chunks = chunk_text("字" * 250, size=100, overlap=0)

    assert [len(chunk) for chunk in chunks] == [100, 100, 50]


def test_ensure_indexes_once_and_skips_unchanged(library, tmp_path):
    index = _index(library, tmp_path)
    try:
        first = index.ensure()
        second = index.ensure()

        assert first["embedded"] >= 2
        assert second["embedded"] == 0
        assert second["skipped"] == 2
        assert index.state == "ready"
        # Text mirror is written for retrieval without re-parsing binaries.
        assert (tmp_path / "cache" / ".text" / "hr" / "内推制度.md.txt").exists()
    finally:
        index.close()


def test_search_returns_the_matching_source(library, tmp_path):
    index = _index(library, tmp_path)
    try:
        index.ensure()

        hits = index.search("内推奖励", top_k=2)

        assert hits
        assert hits[0]["source"] == "hr/内推制度.md"
        assert "推荐" in hits[0]["text"]
    finally:
        index.close()


def test_changed_file_is_reindexed(library, tmp_path):
    index = _index(library, tmp_path)
    try:
        index.ensure()
        (library / "考勤.md").write_text("# 考勤\n改为十点上班。\n", encoding="utf-8")

        summary = index.ensure()

        assert summary["embedded"] >= 1
        assert summary["skipped"] == 1
        assert "十点" in index.render("几点上班")
    finally:
        index.close()


def test_removed_file_drops_its_vectors(library, tmp_path):
    index = _index(library, tmp_path)
    try:
        index.ensure()
        (library / "考勤.md").unlink()

        summary = index.ensure()

        assert summary["removed"] == 1
        assert all(hit["source"] != "考勤.md" for hit in index.search("上班"))
    finally:
        index.close()


def test_cache_survives_a_new_run(library, tmp_path):
    """A new run must not re-embed a library it already indexed.

    The working directory is a per-task folder, so the cache lives outside it;
    this guards that the state is actually reused across index instances.
    """
    first = _index(library, tmp_path)
    try:
        first.ensure()
    finally:
        first.close()

    second = _index(library, tmp_path)
    try:
        summary = second.ensure()

        assert summary["embedded"] == 0
        assert summary["skipped"] == 2
        assert second.search("内推奖励")
    finally:
        second.close()


def test_unreadable_file_is_recorded_not_indexed(library, tmp_path):
    # A screenshot has no text layer, which is the realistic "cannot read this"
    # case: the file must be reported, never silently embedded as empty.
    (library / "截图.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(range(40)))
    index = _index(library, tmp_path)
    try:
        summary = index.ensure()

        manifest = (tmp_path / "cache" / ".rag" / "manifest.json").read_text(
            encoding="utf-8"
        )
        assert summary["unreadable"] == 1
        assert summary["failed"] == 0
        assert "unreadable" in manifest
        assert "截图.png" in manifest
    finally:
        index.close()


def test_build_returns_none_for_platforms_without_embeddings(monkeypatch):
    monkeypatch.setattr(knowledge_index, "env", lambda key, default=None: None)
    options = SimpleNamespace(model_platform="anthropic", api_key="k", api_url=None)

    assert KnowledgeIndex.build("/tmp/knowledge", options) is None


def test_build_uses_env_override_for_openai_compatible(monkeypatch):
    created = {}

    class StubCompatible:
        def __init__(self, model_type, api_key=None, url=None, output_dim=None):
            created.update(
                model_type=model_type, api_key=api_key, url=url
            )

    monkeypatch.setattr(
        knowledge_index,
        "env",
        lambda key, default=None: {
            "embedding_model": "bge-m3",
            "embedding_url": "http://127.0.0.1:9997/v1",
            "embedding_key": "secret",
        }.get(key, default),
    )
    monkeypatch.setattr(
        "camel.embeddings.OpenAICompatibleEmbedding", StubCompatible
    )
    options = SimpleNamespace(model_platform="openai", api_key="k", api_url=None)

    index = KnowledgeIndex.build("/tmp/knowledge", options)

    assert index is not None
    assert created == {
        "model_type": "bge-m3",
        "api_key": "secret",
        "url": "http://127.0.0.1:9997/v1",
    }


def test_toolkit_without_index_tells_agent_to_use_the_listing():
    toolkit = KnowledgeSearchToolkit("project", None)

    message = toolkit.search_knowledge("内推")

    assert "_INDEX.md" in message


def test_system_prompt_only_mentions_search_when_available():
    def render(guidance: str) -> str:
        return KNOWLEDGE_SYS_PROMPT.format(
            knowledge_directory="/k",
            search_guidance=guidance,
            platform_system="Darwin",
            platform_machine="arm64",
            working_directory="/w",
            now_str="now",
        )

    assert "search_knowledge" in render(KNOWLEDGE_SEARCH_GUIDANCE)
    assert "search_knowledge" not in render("")
    assert "search_knowledge" in KNOWLEDGE_SEARCH_GUIDANCE
