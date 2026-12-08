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

"""File system utilities with robust path handling and edge-case safety."""

import html
import logging
import os
import platform
import re
import shutil
import time
import zipfile
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.component.environment import env
from app.exception.exception import PathEscapesBaseError
from app.model.chat import Chat
from app.run_context import get_current_run_context

logger = logging.getLogger("file_utils")

# Windows has a 260-character path limit unless long path support is enabled
MAX_PATH_LENGTH_WIN = 260
MAX_PATH_LENGTH_UNIX = 4096
# Default directory names to skip when listing (list_files)
DEFAULT_SKIP_DIRS = frozenset(
    {".git", "node_modules", "__pycache__", "venv", ".venv", "camel_logs"}
)
# Default file extensions to skip when listing (list_files)
DEFAULT_SKIP_EXTENSIONS: tuple[str, ...] = (".pyc", ".tmp", ".temp")
# Read-only knowledge base feeding the Knowledge Agent
KNOWLEDGE_DIR_ENV = "knowledge_dir"
KNOWLEDGE_DIR_NAME = "knowledge"
# Auto-generated manifest written into the mirrored knowledge directory
KNOWLEDGE_INDEX_FILENAME = "_INDEX.md"
# Preview length kept per file in the index
_KNOWLEDGE_SUMMARY_LIMIT = 140
# Above this many files the planner index falls back to names only, so a huge
# library cannot stall run startup on preview extraction.
_KNOWLEDGE_SUMMARY_MAX_FILES = 300
# File types whose text can be previewed without a heavy parser
_KNOWLEDGE_TEXT_SUFFIXES = frozenset(
    {".md", ".txt", ".csv", ".json", ".yaml", ".yml", ".html", ".htm"}
)
# Directories that never belong to the user's reference material
_KNOWLEDGE_SKIP_DIRS = frozenset({"__pycache__", "node_modules"})
# Small-file copies are latency bound, so fan out once a mirror is non-trivial
_KNOWLEDGE_COPY_WORKERS = 4
_KNOWLEDGE_COPY_PARALLEL_THRESHOLD = 20


def _max_path_length() -> int:
    """Return the platform-appropriate max path length for validation."""
    return (
        MAX_PATH_LENGTH_WIN
        if platform.system() == "Windows"
        else MAX_PATH_LENGTH_UNIX
    )


def _is_under_base(path_real: str, base_real: str) -> bool:
    """Return True if path_real is at or under base_real (both already realpath'd)."""
    base = base_real.rstrip(os.sep)
    return path_real.startswith(base + os.sep) or path_real == base


def _should_skip(
    name: str,
    skip_prefix: str,
    skip_extensions: tuple[str, ...] = (),
) -> bool:
    """Return True if a file or directory name should be excluded from listing."""
    if skip_prefix and name.startswith(skip_prefix):
        return True
    return any(name.endswith(ext) for ext in skip_extensions)


def join_under_base(base: str, *parts: str) -> str | None:
    """Join path parts onto base, ensuring the result stays under base.

    Args:
        base (str): Base directory; must exist as a directory.
        *parts (str): Path components to join onto base.

    Returns:
        str | None: Resolved absolute path if valid and under base, None otherwise.
    """
    if not base or not base.strip():
        return None
    try:
        base_resolved = Path(base).resolve()
        if not base_resolved.is_dir():
            return None
        combined = base_resolved
        for p in parts:
            if p is None or (isinstance(p, str) and ".." in p.split(os.sep)):
                return None
            combined = combined / p
        resolved = combined.resolve()
        try:
            resolved.relative_to(base_resolved)
        except ValueError:
            return None
        if len(str(resolved)) > _max_path_length():
            return None
        return str(resolved)
    except (OSError, RuntimeError) as e:
        logger.debug("join_under_base failed: %s", e)
        return None


def is_safe_path(path: str, base: str) -> bool:
    """Return True if path is under base (realpath) and within path length limits.

    Args:
        path (str): Path to validate (file or directory).
        base (str): Base directory that path must be under.

    Returns:
        bool: True if path resolves under base and within path length limits.
    """
    if not path or not base:
        return False
    try:
        base_real = os.path.realpath(base)
        path_real = os.path.realpath(path)
        if not _is_under_base(path_real, base_real):
            return False
        return len(path_real) <= _max_path_length()
    except (OSError, RuntimeError):
        return False


def resolve_under_base(path: str, base: str) -> str:
    """Resolve path and verify it stays under base. Raises if it escapes.

    Args:
        path (str): Path to resolve (relative or absolute).
        base (str): Base directory that path must be confined to.

    Returns:
        str: Resolved real path.

    Raises:
        ValueError: If path is empty or whitespace.
        PathEscapesBaseError: If path resolves outside base or exceeds path length.
        OSError: If path resolution fails due to filesystem error.
    """
    if not path or not path.strip():
        raise ValueError(f"Path must be non-empty, got: {path!r}")
    base_abs = os.path.abspath(base)
    if not os.path.isdir(base_abs):
        raise PathEscapesBaseError(f"Base is not a directory: {base!r}")
    resolved = os.path.normpath(os.path.join(base_abs, path))
    resolved_real = os.path.realpath(resolved)
    base_real = os.path.realpath(base_abs)
    if not _is_under_base(resolved_real, base_real):
        raise PathEscapesBaseError(
            f"Path escapes base: path={path!r} base={base!r}"
        )
    if len(resolved_real) > _max_path_length():
        raise PathEscapesBaseError(
            f"Path exceeds max length ({len(resolved_real)}): {resolved_real!r}"
        )
    return resolved_real


def normalize_working_path(path: str | Path | None) -> str:
    """
    Normalize and validate a working directory path using pathlib.
    Requires a non-empty path; raises ValueError if path is None or empty.
    For invalid or nonexistent paths, falls back to parent or user home.

    Args:
        path: Working directory path (str or Path). Must be specified.

    Returns:
        Absolute, resolved directory path as a string.

    Raises:
        ValueError: If path is None or empty/whitespace.
    """
    if path is None or not str(path).strip():
        raise ValueError("Working directory path must be specified.")
    p = Path(path).expanduser().resolve()
    try:
        if len(str(p)) > _max_path_length():
            logger.warning("Working path too long, using parent: %s", p)
            p = p.parent
        if not p.exists():
            if p.parent.exists() and p.parent.is_dir():
                return str(p.parent)
            return str(Path.home())
        if p.is_dir():
            return str(p)
        return str(p.parent)
    except (OSError, RuntimeError) as e:
        logger.warning("Invalid working path %r: %s", path, e)
        return str(Path.home())


def list_files(
    dir_path: str,
    base: str | None = None,
    *,
    max_entries: int = 10_000,
    skip_dirs: set[str] | None = None,
    skip_extensions: tuple[str, ...] = DEFAULT_SKIP_EXTENSIONS,
    skip_prefix: str = ".",
    modified_after: float | None = None,
    modified_before: float | None = None,
    max_scanned_entries: int | None = None,
    max_scan_seconds: float | None = None,
    stats: dict[str, float | int] | None = None,
    include_paths: Callable[[tuple[str, ...]], set[str]] | None = None,
    use_default_skips: bool = True,
    priority_extensions: tuple[str, ...] = (),
) -> list[str]:
    """List files under dir_path with optional base confinement and filters.
    If base is set, only returns paths that resolve under base (no traversal).

    Args:
        dir_path (str): Directory to list; must resolve under base when base is set.
        base (str | None): Confinement base (default: cwd). Paths outside this are excluded.
        max_entries (int): Maximum number of file paths to return.
        skip_dirs (set[str] | None): Directory names to skip (default: DEFAULT_SKIP_DIRS).
        skip_extensions (tuple[str, ...]): File extensions to skip (default: DEFAULT_SKIP_EXTENSIONS).
        skip_prefix (str): Skip dirs/files whose name starts with this prefix.
        modified_after (float | None): If set, only include files whose mtime
            is at or after this Unix timestamp. Filtering happens before the
            result limit so recent artifacts are not hidden by older files.
        modified_before (float | None): If set, only include files whose mtime
            is at or before this Unix timestamp. This lets historical Run
            artifact queries exclude files written by later Runs that share a
            direct-write workspace.
        max_scanned_entries (int | None): Optional hard cap on filesystem
            entries visited, including entries filtered out by mtime.
        max_scan_seconds (float | None): Optional wall-clock scan budget.

    Returns:
        List of real absolute file paths under dir_path (subject to filters and max_entries).
    """
    if not dir_path or not dir_path.strip():
        logger.warning("list_files: empty dir_path")
        return []
    resolve_base = base if base else os.getcwd()
    try:
        resolved_dir = resolve_under_base(dir_path, resolve_base)
    except PathEscapesBaseError as e:
        logger.warning("list_files: %s", e)
        return []
    except (ValueError, OSError) as e:
        logger.warning("list_files: invalid dir_path %r: %s", dir_path, e)
        return []
    try:
        if not os.path.isdir(resolved_dir):
            return []
    except OSError:
        return []
    base_real = os.path.realpath(resolve_base)
    skip_dirs = set(DEFAULT_SKIP_DIRS if use_default_skips else ()).union(
        skip_dirs or set()
    )
    result: list[str] = []
    priority_count = 0
    scan_started = time.perf_counter()
    realpath_elapsed = 0.0
    symlink_count = 0
    scanned_entries = 0
    scan_limited = False

    def record_stats() -> None:
        if stats is None:
            return
        stats["scan_elapsed_ms"] = (time.perf_counter() - scan_started) * 1000
        stats["realpath_elapsed_ms"] = realpath_elapsed * 1000
        stats["symlink_count"] = symlink_count
        stats["scanned_entries"] = scanned_entries
        stats["scan_limited"] = int(scan_limited)

    def budget_exhausted() -> bool:
        nonlocal scan_limited
        if (
            max_scanned_entries is not None
            and scanned_entries >= max_scanned_entries
        ):
            scan_limited = True
            return True
        if (
            max_scan_seconds is not None
            and time.perf_counter() - scan_started >= max_scan_seconds
        ):
            scan_limited = True
            return True
        return False

    try:
        for root, dirs, files in os.walk(resolved_dir, followlinks=False):
            scanned_entries += 1 + len(dirs)
            if budget_exhausted():
                record_stats()
                return result
            dirs[:] = [
                d
                for d in dirs
                if d not in skip_dirs and not _should_skip(d, skip_prefix)
            ]
            if include_paths is not None:
                directory_paths = tuple(
                    os.path.join(root, d) + os.sep for d in dirs
                )
                allowed_dirs = include_paths(directory_paths)
                dirs[:] = [
                    d
                    for d in dirs
                    if os.path.join(root, d) + os.sep in allowed_dirs
                ]
            allowed_files = None
            for index, name in enumerate(files):
                scanned_entries += 1
                if budget_exhausted():
                    record_stats()
                    return result
                if include_paths is not None and index % 500 == 0:
                    # Consume each verified batch before classifying the next;
                    # a later timeout must not discard completed candidates.
                    allowed_files = include_paths(
                        tuple(
                            os.path.join(root, entry)
                            for entry in files[index : index + 500]
                        )
                    )
                if _should_skip(name, skip_prefix, skip_extensions):
                    continue
                if (
                    allowed_files is not None
                    and os.path.join(root, name) not in allowed_files
                ):
                    continue
                try:
                    file_path = os.path.join(root, name)
                    if (
                        modified_after is not None
                        or modified_before is not None
                    ):
                        file_mtime = os.stat(
                            file_path, follow_symlinks=False
                        ).st_mtime
                        if (
                            modified_after is not None
                            and file_mtime < modified_after
                        ):
                            continue
                        if (
                            modified_before is not None
                            and file_mtime > modified_before
                        ):
                            continue
                    if os.path.islink(file_path):
                        symlink_count += 1
                        realpath_started = time.perf_counter()
                        real_path = os.path.realpath(file_path)
                        realpath_elapsed += (
                            time.perf_counter() - realpath_started
                        )
                        if not _is_under_base(real_path, base_real):
                            logger.debug(
                                "list_files: skipping %r (escapes base)",
                                file_path,
                            )
                            continue
                        candidate = real_path
                    else:
                        candidate = os.path.normpath(file_path)
                    if (
                        priority_extensions
                        and Path(candidate).suffix.lower()
                        in priority_extensions
                    ):
                        # Every bounded prefix must retain deliverables,
                        # including callers that remove a look-ahead entry.
                        result.insert(priority_count, candidate)
                        priority_count += 1
                    else:
                        result.append(candidate)
                    if priority_extensions and len(result) > max_entries:
                        result.pop()
                        priority_count = min(priority_count, len(result))
                        scan_limited = True
                    if not priority_extensions and len(result) >= max_entries:
                        logger.debug(
                            "list_files hit max_entries=%d", max_entries
                        )
                        record_stats()
                        return result
                except OSError:
                    continue
    except OSError as e:
        logger.warning("list_files failed for %r: %s", dir_path, e)
    record_stats()
    return result


def get_working_directory(options: Chat, task_lock=None) -> str:
    """
    Get the correct working directory for file operations.
    First checks if there's an updated path from improve API call,
    then falls back to environment variable or default path.
    Result is normalized for safety (traversal, length, existence).
    """
    if not task_lock:
        from app.service.task import get_task_lock_if_exists

        task_lock = get_task_lock_if_exists(options.project_id)

    raw: Path | str
    if (
        task_lock
        and hasattr(task_lock, "new_folder_path")
        and task_lock.new_folder_path
    ):
        raw = Path(task_lock.new_folder_path)
    elif task_lock and getattr(task_lock, "working_directory", None):
        raw = Path(task_lock.working_directory)
    elif (
        context := get_current_run_context()
    ) is not None and context.project_id == options.project_id:
        raw = context.working_directory
    else:
        raw = Path(env("file_save_path", options.file_save_path()))

    return normalize_working_path(raw)


def resolve_knowledge_source() -> Path | None:
    """Locate the read-only knowledge base that feeds the Knowledge Agent.

    Resolution order keeps developer runs and packaged builds on the same
    contract:

    1. ``knowledge_dir`` environment setting (explicit override).
    2. ``<repo root>/knowledge`` (development checkout).
    3. ``~/.eigent/knowledge`` (user-level fallback for packaged builds).
    """
    candidates: list[Path] = []

    configured = env(KNOWLEDGE_DIR_ENV)
    if configured and str(configured).strip():
        candidates.append(Path(str(configured)).expanduser())

    # backend/app/utils/file_utils.py -> repo root
    candidates.append(Path(__file__).resolve().parents[3] / "knowledge")
    candidates.append(Path.home() / ".eigent" / "knowledge")

    for candidate in candidates:
        try:
            if candidate.is_dir():
                return candidate.resolve()
        except OSError:
            continue
    return None


def iter_knowledge_files(root: Path) -> Iterator[tuple[Path, Path]]:
    """Yield ``(relative_path, absolute_path)`` for every reference file.

    Walks sub-directories so a classified library keeps working: users are
    expected to grow ``knowledge/`` into topic folders, not a flat pile. Hidden
    entries and the generated manifest are skipped.
    """
    try:
        candidates = sorted(root.rglob("*"))
    except OSError:
        return
    for path in candidates:
        try:
            if not path.is_file():
                continue
            rel = path.relative_to(root)
        except (OSError, ValueError):
            continue
        if any(part.startswith(".") for part in rel.parts):
            continue
        if any(part in _KNOWLEDGE_SKIP_DIRS for part in rel.parts):
            continue
        if path.name == KNOWLEDGE_INDEX_FILENAME:
            continue
        yield rel, path


def _normalise_preview(text: str, limit: int) -> str:
    """Flatten extracted text into one readable preview line."""
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[#*`>_~|]+", " ", text)
    text = re.sub(r"[\s\u3000]+", " ", text).strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def _ooxml_text(path: Path) -> str:
    """Pull raw text out of a docx, pptx or xlsx without a parser dependency."""
    suffix = path.suffix.lower()
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.namelist()
            if suffix == ".pptx":
                slides = sorted(
                    name
                    for name in members
                    if name.startswith("ppt/slides/slide") and name.endswith(".xml")
                )
                pattern = re.compile(r"<a:t[^>]*>([^<]*)</a:t>")
                parts: list[str] = []
                for name in slides[:3]:
                    parts.extend(
                        pattern.findall(
                            archive.read(name).decode("utf-8", "ignore")
                        )
                    )
                return " ".join(parts)
            if suffix == ".docx":
                member = "word/document.xml"
                pattern = re.compile(r"<w:t[^>]*>([^<]*)</w:t>")
            elif suffix == ".xlsx":
                member = "xl/sharedStrings.xml"
                pattern = re.compile(r"<t[^>]*>([^<]*)</t>")
            else:
                return ""
            if member not in members:
                return ""
            raw = archive.read(member).decode("utf-8", "ignore")
            return " ".join(pattern.findall(raw))
    except (OSError, zipfile.BadZipFile):
        return ""


def _plain_text(path: Path, limit_bytes: int = 4096) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")[:limit_bytes]
    except OSError:
        return ""


def _pdf_text(path: Path) -> str:
    """Extract the first page of a PDF; empty for scanned documents."""
    try:
        from markitdown import MarkItDown
    except ImportError:
        return ""
    try:
        result = MarkItDown().convert_local(str(path))
        return getattr(result, "text_content", "") or ""
    except Exception:
        return ""


def _ooxml_paragraphs(
    archive: zipfile.ZipFile, member: str, text_pattern: str
) -> list[str]:
    """Read one OOXML part as paragraphs instead of a single run of text.

    Paragraph boundaries matter for retrieval: a chunk that starts mid-section
    retrieves badly, so newlines are reconstructed from the XML block splits.
    """
    if member not in archive.namelist():
        return []
    raw = archive.read(member).decode("utf-8", "ignore")
    paragraphs: list[str] = []
    for block in re.split(r"</w:p>|</a:p>", raw):
        pieces = re.findall(text_pattern, block)
        if not pieces:
            continue
        line = html.unescape("".join(pieces)).strip()
        if line:
            paragraphs.append(line)
    return paragraphs


def _slide_order(name: str) -> int:
    match = re.search(r"(\d+)\.xml$", name)
    return int(match.group(1)) if match else 0


def _docx_full_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as archive:
            paragraphs = _ooxml_paragraphs(
                archive, "word/document.xml", r"<w:t[^>]*>([^<]*)</w:t>"
            )
    except (OSError, zipfile.BadZipFile):
        return ""
    return "\n".join(paragraphs)


def _pptx_full_text(path: Path) -> str:
    """Read every slide, not just the first three used for previews."""
    try:
        with zipfile.ZipFile(path) as archive:
            slides = sorted(
                (
                    name
                    for name in archive.namelist()
                    if name.startswith("ppt/slides/slide")
                    and name.endswith(".xml")
                ),
                key=_slide_order,
            )
            lines: list[str] = []
            for name in slides:
                lines.extend(
                    _ooxml_paragraphs(
                        archive, name, r"<a:t[^>]*>([^<]*)</a:t>"
                    )
                )
    except (OSError, zipfile.BadZipFile):
        return ""
    return "\n".join(lines)


def _xlsx_full_text(path: Path) -> str:
    """Read every sheet cell by cell; sharedStrings alone loses sheet order."""
    try:
        from openpyxl import load_workbook
    except ImportError:
        try:
            with zipfile.ZipFile(path) as archive:
                return " ".join(
                    html.unescape(value)
                    for value in _ooxml_paragraphs(
                        archive,
                        "xl/sharedStrings.xml",
                        r"<t[^>]*>([^<]*)</t>",
                    )
                )
        except (OSError, zipfile.BadZipFile):
            return ""

    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception:
        return ""
    lines: list[str] = []
    try:
        for sheet in workbook.worksheets:
            lines.append(f"## {sheet.title}")
            for row in sheet.iter_rows(values_only=True):
                cells = [str(cell).strip() for cell in row if cell not in (None, "")]
                if cells:
                    lines.append(" | ".join(cells))
    except Exception:
        return "\n".join(lines)
    finally:
        try:
            workbook.close()
        except Exception:
            pass
    return "\n".join(lines)


def _html_full_text(path: Path) -> str:
    raw = _plain_text(path, limit_bytes=4_000_000)
    raw = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?s)<[^>]+>", "\n", raw)
    raw = html.unescape(raw)
    lines = (line.strip() for line in raw.splitlines())
    return "\n".join(line for line in lines if line)


def extract_document_text(path: Path) -> str:
    """Return the full plain text of a reference file.

    Unlike :func:`summarize_knowledge_file` this does not truncate, because the
    semantic index needs the whole document. An empty string means "no
    extractable text" — a scanned PDF or an unsupported binary — and callers
    must not read it as "this document is empty".
    """
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return _docx_full_text(path)
    if suffix == ".pptx":
        return _pptx_full_text(path)
    if suffix == ".xlsx":
        return _xlsx_full_text(path)
    if suffix in {".html", ".htm"}:
        return _html_full_text(path)
    if suffix in _KNOWLEDGE_TEXT_SUFFIXES:
        try:
            return path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ""
    if suffix == ".pdf":
        return _pdf_text(path)
    return ""


def summarize_knowledge_file(
    path: Path, limit: int = _KNOWLEDGE_SUMMARY_LIMIT
) -> str:
    """Return a one-line preview of a reference file.

    Empty when the format is unsupported or the text cannot be extracted, which
    includes scanned PDFs. Callers treat empty as "no preview", never as
    "empty document".
    """
    suffix = path.suffix.lower()
    if suffix in {".docx", ".pptx", ".xlsx"}:
        raw = _ooxml_text(path)
    elif suffix in _KNOWLEDGE_TEXT_SUFFIXES:
        raw = _plain_text(path)
    elif suffix == ".pdf":
        raw = _pdf_text(path)
    else:
        return ""
    return _normalise_preview(raw, limit)


def _strip_duplicate_title(text: str, stem: str) -> str:
    """Drop a preview prefix that merely repeats the file name.

    Most documents open with their own title, so without this the index renders
    "内推制度.docx — 内推制度 …" and wastes the preview budget.
    """

    def squeeze(value: str) -> str:
        return re.sub(r"[\s\-—_()（）.．:：]+", "", value).lower()

    target = squeeze(stem)
    if len(target) < 4 or not squeeze(text).startswith(target):
        return text
    position = 0
    matched = 0
    while position < len(text) and matched < len(target):
        if squeeze(text[position]):
            matched += 1
        position += 1
    return text[position:].lstrip(" ：:—-·、")


def _format_file_entry(name: str, summary: str, limit: int) -> str:
    """Render one index entry as ``name — preview``."""
    summary = _strip_duplicate_title(summary, Path(name).stem)
    summary = _normalise_preview(summary, limit)
    return f"{name} — {summary}" if summary else name


def build_knowledge_digest(
    root: Path, max_files: int = _KNOWLEDGE_SUMMARY_MAX_FILES
) -> dict[str, str]:
    """Map relative path to a short preview for the whole library.

    Extraction is skipped entirely above ``max_files`` so a very large library
    cannot delay run startup; the index then falls back to names only.
    """
    try:
        entries = list(iter_knowledge_files(root))
    except OSError:
        return {}
    if len(entries) > max_files:
        return {}
    return {
        rel.as_posix(): summarize_knowledge_file(path)
        for rel, path in entries
    }


def _group_knowledge_files(root: Path) -> dict[str, list[str]]:
    """Group reference file names by their folder, relative to ``root``."""
    groups: dict[str, list[str]] = {}
    for rel, _ in iter_knowledge_files(root):
        folder = rel.parent.as_posix()
        if folder in ("", "."):
            folder = "(root)"
        groups.setdefault(folder, []).append(rel.name)
    return groups


def _top_level_counts(
    groups: dict[str, list[str]]
) -> list[tuple[str, int, int]]:
    """Roll folders up to top-level topics.

    Returns ``(topic, file_count, subfolder_count)``. Rolling up keeps the
    planner index independent of how many files the library grows to: only the
    number of topics, which the user curates, affects its size.
    """
    files: dict[str, int] = {}
    folders: dict[str, set[str]] = {}
    for folder, names in groups.items():
        if folder == "(root)":
            files["(root)"] = files.get("(root)", 0) + len(names)
            continue
        top = folder.split("/")[0]
        files[top] = files.get(top, 0) + len(names)
        folders.setdefault(top, set()).add(folder)
    return [
        (topic, files[topic], len(folders.get(topic, ())))
        for topic in sorted(files)
    ]


def build_knowledge_index(
    root: Path | None = None,
    *,
    max_topics: int = 40,
) -> str:
    """Describe the library to the planner as topics, not as files.

    Enumerating files cannot survive a library that keeps growing: any listing
    is either truncated or stale, and previews tie the index to specific file
    formats. Topics do not have that problem — the planner only needs to know
    which areas of material exist, and the Knowledge Agent locates the actual
    files once it owns the subtask.

    Returns an empty string when there is no knowledge base.
    """
    source = root if root is not None else resolve_knowledge_source()
    if source is None:
        return ""
    try:
        groups = _group_knowledge_files(source)
    except OSError:
        return ""
    total = sum(len(names) for names in groups.values())
    if total == 0:
        return ""

    topics = _top_level_counts(groups)
    folder_unit = "folder" if len(groups) == 1 else "folders"
    lines = [
        f"`knowledge/` holds {total} files under {len(groups)} {folder_unit}. "
        f"Top-level areas:"
    ]
    for topic, file_count, subfolder_count in topics[:max_topics]:
        count_unit = "file" if file_count == 1 else "files"
        if topic == "(root)":
            lines.append(
                f"- `knowledge/` — {file_count} {count_unit} at the root"
            )
            continue
        detail = f"{file_count} {count_unit}"
        if subfolder_count > 1:
            detail += f" across {subfolder_count} subfolders"
        lines.append(f"- `knowledge/{topic}/` — {detail}")
    hidden = len(topics) - max_topics
    if hidden > 0:
        lines.append(f"- …and {hidden} more top-level areas.")
    return "\n".join(lines)


def write_knowledge_index(root: Path) -> str | None:
    """Write the full manifest to ``<root>/_INDEX.md`` for the worker.

    The planner gets the capped summary; the Knowledge Agent reads this file
    for the complete listing instead of walking the tree repeatedly.
    """
    try:
        groups = _group_knowledge_files(root)
    except OSError:
        return None
    if not groups:
        return None

    lines = [
        "# Knowledge base index",
        "",
        "Auto-generated on every run. This file is a directory listing with",
        "short content previews, not a reference document; never cite it as a",
        "source and never quote a preview as the document's exact wording.",
        "",
    ]
    digest = build_knowledge_digest(root)
    for folder in sorted(groups):
        heading = "knowledge/" if folder == "(root)" else f"knowledge/{folder}"
        lines.append(f"## {heading}")
        prefix = "" if folder == "(root)" else f"{folder}/"
        for name in sorted(groups[folder]):
            summary = digest.get(f"{prefix}{name}", "")
            if summary:
                lines.append(
                    "- " + _format_file_entry(name, summary, _KNOWLEDGE_SUMMARY_LIMIT)
                )
            else:
                lines.append(f"- {name} — (no extractable text)")
        lines.append("")
    target = root / KNOWLEDGE_INDEX_FILENAME
    try:
        target.write_text("\n".join(lines), encoding="utf-8")
        return str(target)
    except OSError as e:
        logger.warning("Failed to write knowledge index %s: %s", target, e)
        return None


def _copy_knowledge_file(pair: tuple[Path, Path]) -> bool:
    """Copy one reference file, reporting failure instead of raising."""
    source, target = pair
    try:
        shutil.copy2(source, target)
        return True
    except OSError as e:
        logger.warning("Failed to copy knowledge file %s: %s", source, e)
        return False


def sync_knowledge_to_project(working_directory: str) -> str | None:
    """Mirror the knowledge base into ``<working_directory>/knowledge``.

    Worker file tools are scoped to the project workspace, so the repository
    ``knowledge/`` directory is unreachable from inside a run. Mirroring it
    into the workspace makes the knowledge base readable with a stable
    relative path on every platform, and keeps the original files untouched.

    The copy is recursive so topic folders survive, and idempotent by
    ``(mtime, size)`` so repeated runs only transfer what changed. A generated
    ``_INDEX.md`` manifest is refreshed on every sync.

    Returns the destination path, or ``None`` when there is no knowledge
    source or the copy failed.
    """
    src = resolve_knowledge_source()
    if src is None:
        return None

    dst = Path(working_directory) / KNOWLEDGE_DIR_NAME
    try:
        dst.mkdir(parents=True, exist_ok=True)
        pending: list[tuple[Path, Path]] = []
        ensured_dirs: set[Path] = set()
        for rel, item in iter_knowledge_files(src):
            target = dst / rel
            parent = target.parent
            if parent not in ensured_dirs:
                try:
                    parent.mkdir(parents=True, exist_ok=True)
                except OSError:
                    continue
                ensured_dirs.add(parent)
            try:
                source_stat = item.stat()
            except OSError:
                continue
            try:
                target_stat = target.stat()
                if (
                    target_stat.st_mtime >= source_stat.st_mtime
                    and target_stat.st_size == source_stat.st_size
                ):
                    continue
            except OSError:
                pass
            pending.append((item, target))

        if len(pending) < _KNOWLEDGE_COPY_PARALLEL_THRESHOLD:
            copied = sum(1 for pair in pending if _copy_knowledge_file(pair))
        else:
            with ThreadPoolExecutor(
                max_workers=_KNOWLEDGE_COPY_WORKERS
            ) as pool:
                copied = sum(pool.map(_copy_knowledge_file, pending))
        write_knowledge_index(dst)
        logger.debug(
            "Synced knowledge base to project",
            extra={
                "source": str(src),
                "destination": str(dst),
                "copied": copied,
            },
        )
        return str(dst)
    except OSError as e:
        logger.warning(
            "Failed to sync knowledge base (%s) to project %s: %s",
            src,
            working_directory,
            e,
            exc_info=True,
        )
        return None



def sync_eigent_skills_to_project(working_directory: str) -> None:
    """
    Copy skills from ~/.eigent/skills into the project's .eigent/skills
    so the agent can load and execute them from the project working directory.
    """
    src = Path.home() / ".eigent" / "skills"
    dst = Path(working_directory) / ".eigent" / "skills"
    if not src.is_dir():
        return
    try:
        dst.mkdir(parents=True, exist_ok=True)
        for skill_dir in src.iterdir():
            if skill_dir.is_dir():
                dest_skill = dst / skill_dir.name
                if dest_skill.exists():
                    shutil.rmtree(dest_skill)
                shutil.copytree(skill_dir, dest_skill)
        logger.debug(
            "Synced eigent skills to project",
            extra={
                "working_directory": working_directory,
                "destination": str(dst),
            },
        )
    except OSError as e:
        logger.warning(
            "Failed to sync ~/.eigent/skills to project %s: %s",
            working_directory,
            e,
            exc_info=True,
        )
