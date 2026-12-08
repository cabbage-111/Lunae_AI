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
"""Semantic index over the local knowledge base.

The task planner only ever sees folder names, and the Knowledge Agent can only
open files one by one. Neither can answer "which file talks about this" when a
library grows past a few dozen documents, because the question and the wording
inside the document rarely match. This module builds a local vector index so
recall works on meaning instead of file names.

Design constraints:

* Chunking is done here, not through CAMEL's ``VectorRetriever``, because that
  path requires ``unstructured`` (and ``nltk``), which this project does not
  ship. Owning the chunker also keeps every format on one code path.
* The collection is bound to the embedding model and its dimension. Switching
  providers therefore creates a fresh collection instead of colliding with
  vectors of a different width.
* Ingestion is incremental and hash-based. Only new or changed files are
  embedded; deleted files have their vectors removed.
* Every failure path degrades to "no semantic search". The Knowledge Agent keeps
  working with ``_INDEX.md`` and the file tools, so an embedding outage can
  never block a run.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from app.component.environment import env
from app.utils.file_utils import extract_document_text, iter_knowledge_files

logger = logging.getLogger(__name__)

TEXT_DIR_NAME = ".text"
META_DIR_NAME = ".rag"
MANIFEST_NAME = "manifest.json"
META_NAME = "meta.json"
LOCK_NAME = "ingest.lock"

DEFAULT_CHUNK_SIZE = 600
DEFAULT_CHUNK_OVERLAP = 120
DEFAULT_TOP_K = 6
EMBED_BATCH_SIZE = 32
STORAGE_PATH = Path("~/.eigent/rag_storage")
#: Ingestion state keyed by knowledge source, shared across runs and projects.
CACHE_ROOT = Path("~/.eigent/knowledge_cache")

_EMBEDDING_NAMESPACE = uuid.UUID("6f9619ff-8b86-d011-b42d-00c04fc964ff")

#: Sentences break here when a paragraph is longer than one chunk.
_SENTENCE_BREAK = re.compile(r"(?<=[。！？；!?;\n])")


class EmbeddingUnavailable(RuntimeError):
    """Raised when no embedding endpoint can be configured for this run."""


def _default_cache_root(source: Path) -> Path:
    """Stable cache directory for one knowledge source.

    Keyed by the resolved source path so two different libraries never share a
    manifest, and so the same library keeps its ingestion state across runs.
    """
    try:
        identity = str(source.resolve())
    except OSError:
        identity = str(source)
    digest = hashlib.sha1(identity.encode(), usedforsecurity=False).hexdigest()[:12]
    return CACHE_ROOT.expanduser() / digest


def chunk_text(
    text: str,
    size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[str]:
    """Split plain text into overlapping chunks of roughly ``size`` chars.

    Paragraphs are kept whole while they fit, because a chunk cut mid-argument
    retrieves badly. Long paragraphs fall back to sentence boundaries, and only
    pathological input (no punctuation at all) is hard-cut.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []

    chunks: list[str] = []
    buffer = ""
    for paragraph in re.split(r"\n+", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) <= size:
            if not buffer:
                buffer = paragraph
            elif len(buffer) + len(paragraph) + 1 <= size:
                buffer = f"{buffer}\n{paragraph}"
            else:
                chunks.append(buffer)
                buffer = paragraph
            continue
        if buffer:
            chunks.append(buffer)
            buffer = ""
        chunks.extend(_split_long_paragraph(paragraph, size))
    if buffer:
        chunks.append(buffer)

    if overlap <= 0 or len(chunks) < 2:
        return chunks
    stitched = [chunks[0]]
    for previous, current in zip(chunks, chunks[1:]):
        tail = previous[-overlap:] if len(previous) > overlap else previous
        stitched.append(f"{tail}\n{current}" if tail else current)
    return stitched


def _split_long_paragraph(paragraph: str, size: int) -> list[str]:
    parts: list[str] = []
    buffer = ""
    for sentence in _SENTENCE_BREAK.split(paragraph):
        if not sentence:
            continue
        if len(sentence) > size:
            if buffer:
                parts.append(buffer)
                buffer = ""
            for start in range(0, len(sentence), size):
                parts.append(sentence[start : start + size])
            continue
        if len(buffer) + len(sentence) <= size:
            buffer += sentence
        else:
            parts.append(buffer)
            buffer = sentence
    if buffer:
        parts.append(buffer)
    return parts


def resolve_embedding(options: Any):
    """Build the embedding model for this run, or return ``None``.

    Order:

    1. ``embedding_model`` env (plus optional ``embedding_url`` /
       ``embedding_key``) for any OpenAI-compatible endpoint.
    2. The run's own provider key when the platform is OpenAI.

    Any other platform has no known embedding endpoint, so semantic search stays
    off rather than guessing a model name that will 404.
    """
    configured = (env("embedding_model") or "").strip()
    if configured:
        from camel.embeddings import OpenAICompatibleEmbedding

        return OpenAICompatibleEmbedding(
            model_type=configured,
            api_key=(env("embedding_key") or "").strip() or options.api_key,
            url=(env("embedding_url") or "").strip() or options.api_url,
        )

    platform = str(getattr(options, "model_platform", "") or "").lower()
    if platform != "openai":
        return None

    try:
        from app.model.subscription_runtime import is_subscription_auth

        if is_subscription_auth(options):
            # Subscription auth exchanges a session token; it carries no
            # embeddings entitlement.
            return None
    except Exception:  # pragma: no cover - defensive, resolver is optional
        logger.debug("Subscription check failed for embedding setup")

    from camel.embeddings import OpenAIEmbedding

    return OpenAIEmbedding(
        model_type=(env("embedding_model_type") or "text-embedding-3-small"),
        api_key=options.api_key,
        url=options.api_url,
    )


class KnowledgeIndex:
    """Lazily built, incrementally updated vector index for one knowledge base.

    The instance is created eagerly (cheap) and built in a worker thread, so the
    agent can start while embedding is still running. Searches issued before the
    build finishes return a "still building" notice instead of blocking.
    """

    def __init__(
        self,
        knowledge_root: str | Path,
        embedding: Any,
        storage_root: Path | None = None,
        cache_root: Path | None = None,
    ) -> None:
        self.root = Path(knowledge_root)
        self.embedding = embedding
        self._storage_root = storage_root or STORAGE_PATH.expanduser()
        # Ingestion state must outlive a single run: the working directory is a
        # per-task folder, so caching there would re-embed the whole library on
        # every task. Key the cache by source path instead.
        self._cache = (
            Path(cache_root)
            if cache_root is not None
            else _default_cache_root(self.root)
        )
        self._storage = None
        self._dim: int | None = None
        self._collection: str | None = None
        self._lock = threading.Lock()
        # Ingestion runs in a worker thread while searches may arrive from the
        # agent thread, so storage creation needs its own guard.
        self._storage_lock = threading.Lock()
        self._state = "idle"
        self._last_error: str | None = None
        self._stats: dict[str, Any] = {}

    # -- construction -----------------------------------------------------
    @classmethod
    def build(
        cls, knowledge_root: str | Path, options: Any
    ) -> KnowledgeIndex | None:
        """Return an index for ``options``, or ``None`` when embeddings are off."""
        try:
            embedding = resolve_embedding(options)
        except Exception as e:  # pragma: no cover - provider init failures
            logger.warning("Could not configure embeddings: %s", e)
            return None
        if embedding is None:
            logger.info(
                "Semantic knowledge search disabled: platform %s has no "
                "embedding endpoint configured",
                getattr(options, "model_platform", "unknown"),
            )
            return None
        return cls(knowledge_root, embedding)

    @property
    def state(self) -> str:
        return self._state

    @property
    def stats(self) -> dict[str, Any]:
        return dict(self._stats)

    # -- meta -------------------------------------------------------------
    def _signature(self) -> str:
        model = str(getattr(self.embedding, "model_type", "") or "")
        url = str(getattr(self.embedding, "url", "") or "")
        return f"{type(self.embedding).__name__}:{model}:{url}"

    def _meta_path(self) -> Path:
        return self._cache / META_DIR_NAME / META_NAME

    def _read_meta(self) -> dict[str, Any]:
        try:
            return json.loads(self._meta_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write_meta(self, payload: dict[str, Any]) -> None:
        path = self._meta_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as e:
            logger.debug("Could not persist index metadata: %s", e)

    def _manifest_path(self) -> Path:
        return self._cache / META_DIR_NAME / MANIFEST_NAME

    def _read_manifest(self) -> dict[str, Any]:
        try:
            data = json.loads(self._manifest_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_manifest(self, manifest: dict[str, Any]) -> None:
        path = self._manifest_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        except OSError as e:
            logger.warning("Could not save knowledge index manifest: %s", e)

    # -- storage ----------------------------------------------------------
    def _ensure_dim(self) -> int:
        if self._dim is not None:
            return self._dim
        meta = self._read_meta()
        if meta.get("signature") == self._signature() and meta.get("dim"):
            self._dim = int(meta["dim"])
            return self._dim
        probe = self.embedding.embed("dimension probe")
        self._dim = len(probe)
        return self._dim

    def _ensure_storage(self):
        if self._storage is not None:
            return self._storage
        with self._storage_lock:
            if self._storage is not None:
                return self._storage
            return self._open_storage()

    def _open_storage(self):
        from camel.storages import QdrantStorage

        dim = self._ensure_dim()
        meta = self._read_meta()
        signature = self._signature()
        if meta.get("signature") == signature and meta.get("collection"):
            collection = str(meta["collection"])
        else:
            digest = hashlib.sha1(
                signature.encode(), usedforsecurity=False
            ).hexdigest()[:8]
            collection = f"kb_{digest}_{dim}"
        self._storage_root.mkdir(parents=True, exist_ok=True)
        self._storage = QdrantStorage(
            vector_dim=dim,
            path=str(self._storage_root),
            collection_name=collection,
        )
        self._collection = collection
        self._write_meta(
            {
                "signature": signature,
                "dim": dim,
                "collection": collection,
                "updated_at": int(time.time()),
            }
        )
        return self._storage

    # -- ingest -----------------------------------------------------------
    def ensure(self, force: bool = False) -> dict[str, Any]:
        """Mirror text and embed every new or changed file.

        Safe to call repeatedly and from several runs at once: a file lock
        serialises ingestion and the per-file hash makes a second pass cheap.
        Never raises; failures are reported in the returned summary.
        """
        with self._lock:
            if self._state == "building":
                return dict(self._stats)
            self._state = "building"

        summary = {
            "embedded": 0,
            "skipped": 0,
            "removed": 0,
            "unreadable": 0,
            "failed": 0,
        }
        lock = _FileLock(self._cache / META_DIR_NAME / LOCK_NAME)
        try:
            with lock:
                self._ingest(summary, force=force)
        except Exception as e:
            self._last_error = str(e)
            summary["error"] = str(e)
            logger.warning(
                "Knowledge index build failed, falling back to file reads: %s",
                e,
                exc_info=True,
            )
            self._state = "failed"
            self._stats = summary
            return summary

        self._state = "ready"
        self._stats = summary
        logger.info(
            "Knowledge index ready: %s embedded, %s unchanged, %s removed, "
            "%s unreadable",
            summary["embedded"],
            summary["skipped"],
            summary["removed"],
            summary["unreadable"],
        )
        return summary

    def _ingest(self, summary: dict[str, Any], force: bool = False) -> None:
        storage = self._ensure_storage()
        manifest = self._read_manifest()
        text_dir = self._cache / TEXT_DIR_NAME
        seen: set[str] = set()

        for rel, path in iter_knowledge_files(self.root):
            key = rel.as_posix()
            seen.add(key)
            try:
                text = extract_document_text(path)
            except Exception as e:  # pragma: no cover - parser edge cases
                logger.debug("Could not extract %s: %s", key, e)
                text = ""

            digest = hashlib.sha1(
                text.encode("utf-8", "ignore"), usedforsecurity=False
            ).hexdigest()[:16]
            previous = manifest.get(key) or {}
            if not force and previous.get("hash") == digest:
                summary["skipped"] += 1
                continue

            self._write_mirror(text_dir, rel, text)
            self._drop_vectors(storage, key)

            if not text.strip():
                manifest[key] = {"hash": digest, "status": "unreadable"}
                summary["unreadable"] += 1
                continue

            chunks = chunk_text(text)
            if not chunks:
                manifest[key] = {"hash": digest, "status": "unreadable"}
                summary["unreadable"] += 1
                continue

            try:
                written = self._embed_and_store(storage, key, chunks)
            except Exception as e:
                summary["failed"] += 1
                logger.warning("Embedding failed for %s: %s", key, e)
                continue

            manifest[key] = {
                "hash": digest,
                "status": "indexed",
                "chunks": written,
                "chars": len(text),
            }
            summary["embedded"] += written

        for stale in [k for k in manifest if k not in seen]:
            self._drop_vectors(storage, stale)
            try:
                (text_dir / f"{stale}.txt").unlink()
            except OSError:
                pass
            manifest.pop(stale, None)
            summary["removed"] += 1

        self._write_manifest(manifest)

    def _write_mirror(self, text_dir: Path, rel: Path, text: str) -> None:
        target = text_dir / rel.parent / f"{rel.name}.txt"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        except OSError as e:
            logger.debug("Could not write text mirror for %s: %s", rel, e)

    def _drop_vectors(self, storage, key: str) -> None:
        try:
            storage.delete(payload_filter={"source": key})
        except Exception as e:  # collection or point may not exist yet
            logger.debug("No vectors dropped for %s: %s", key, e)

    def _embed_and_store(self, storage, key: str, chunks: list[str]) -> int:
        from camel.storages.vectordb_storages.base import VectorRecord

        written = 0
        for start in range(0, len(chunks), EMBED_BATCH_SIZE):
            batch = chunks[start : start + EMBED_BATCH_SIZE]
            vectors = self.embedding.embed_list(batch)
            records = []
            for offset, (chunk, vector) in enumerate(zip(batch, vectors)):
                index = start + offset
                records.append(
                    VectorRecord(
                        vector=[float(v) for v in vector],
                        id=str(
                            uuid.uuid5(_EMBEDDING_NAMESPACE, f"{key}#{index}")
                        ),
                        payload={
                            "source": key,
                            "chunk": index,
                            "text": chunk,
                        },
                    )
                )
            storage.add(records)
            written += len(records)
        return written

    def close(self) -> None:
        """Release the local Qdrant handle.

        Qdrant's client complains noisily if it is finalised during interpreter
        shutdown, so callers that own the index can close it deterministically.
        """
        storage = self._storage
        self._storage = None
        if storage is None:
            return
        try:
            storage.close_client()
        except Exception as e:  # pragma: no cover - best effort
            logger.debug("Could not close knowledge index storage: %s", e)

    # -- query ------------------------------------------------------------
    def search(
        self, query: str, top_k: int = DEFAULT_TOP_K
    ) -> list[dict[str, Any]]:
        """Return up to ``top_k`` matching chunks with their source file."""
        from camel.storages.vectordb_storages.base import VectorDBQuery

        query = (query or "").strip()
        if not query:
            return []
        storage = self._ensure_storage()
        vector = self.embedding.embed(query)
        results = storage.query(
            VectorDBQuery(query_vector=[float(v) for v in vector], top_k=top_k)
        )
        hits: list[dict[str, Any]] = []
        for item in results:
            record = getattr(item, "record", None)
            payload = getattr(record, "payload", None) or {}
            text = str(payload.get("text", "")).strip()
            if not text:
                continue
            hits.append(
                {
                    "source": str(payload.get("source", "")),
                    "chunk": payload.get("chunk"),
                    "text": text,
                    "similarity": float(getattr(item, "similarity", 0.0)),
                }
            )
        return hits

    def render(self, query: str, top_k: int = DEFAULT_TOP_K) -> str:
        """Search and format the result for a tool response."""
        hits = self.search(query, top_k=top_k)
        if not hits:
            return (
                "No semantic match in the knowledge base. Try a different "
                "wording, or read `_INDEX.md` and open the likely files."
            )
        lines = [f"Top {len(hits)} match(es) for: {query}", ""]
        for position, hit in enumerate(hits, 1):
            source = hit["source"] or "(unknown)"
            lines.append(f"{position}. knowledge/{source}")
            lines.append(hit["text"])
            lines.append("")
        lines.append(
            "These are excerpts, not the whole document. Open the listed file "
            "before quoting anything as complete or authoritative."
        )
        return "\n".join(lines)


class _FileLock:
    """Cross-process advisory lock with a bounded wait.

    Two runs can start at the same moment, and without this both would embed the
    same library and race on the manifest. On timeout the lock is skipped rather
    than blocking the run: worst case is duplicated work, never a dead process.
    """

    def __init__(self, path: Path, timeout: float = 180.0) -> None:
        self.path = Path(path)
        self.timeout = timeout
        self._handle = None

    def __enter__(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._handle = open(self.path, "a+b")
        except OSError as e:
            logger.debug("Could not open ingest lock: %s", e)
            return self
        deadline = time.time() + self.timeout
        while True:
            try:
                self._lockfile()
                return self
            except OSError:
                if time.time() >= deadline:
                    logger.warning(
                        "Knowledge ingest lock busy after %.0fs; continuing "
                        "without it",
                        self.timeout,
                    )
                    return self
                time.sleep(0.2)

    def _lockfile(self) -> None:
        if os.name == "nt":  # pragma: no cover - windows path
            import msvcrt

            self._handle.seek(0)
            msvcrt.locking(self._handle.fileno(), msvcrt.LK_NBLCK, 1)
            return
        import fcntl

        fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def __exit__(self, *exc_info) -> None:
        if self._handle is None:
            return
        try:
            if os.name == "nt":  # pragma: no cover - windows path
                import msvcrt

                self._handle.seek(0)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            try:
                self._handle.close()
            except OSError:
                pass
            self._handle = None
