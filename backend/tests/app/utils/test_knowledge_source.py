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

import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.utils.file_utils as file_utils
import app.utils.workforce as workforce_module
from app.agent.prompt import (
    KNOWLEDGE_SYS_PROMPT,
    build_knowledge_decompose_notice,
)
from app.utils.workforce import Workforce


@pytest.fixture()
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A classified library: two levels of folders plus a root-level file."""
    source = tmp_path / "library"
    (source / "hr").mkdir(parents=True)
    (source / "legal" / "contracts").mkdir(parents=True)
    (source / "hr" / "内推制度.docx").write_text("handbook")
    (source / "hr" / "考勤办法.pdf").write_text("attendance")
    (source / "legal" / "contracts" / "NDA模板.docx").write_text("nda")
    (source / "阅读说明.md").write_text("readme")
    monkeypatch.setattr(
        file_utils, "resolve_knowledge_source", lambda: source
    )
    monkeypatch.setattr(
        workforce_module, "resolve_knowledge_source", lambda: source
    )
    return source


def test_sync_mirrors_nested_folders(library: Path, tmp_path: Path):
    working = tmp_path / "work"
    destination = file_utils.sync_knowledge_to_project(str(working))

    assert destination is not None
    assert (working / "knowledge" / "legal" / "contracts" / "NDA模板.docx").exists()
    assert (working / "knowledge" / "hr" / "内推制度.docx").exists()
    assert (working / "knowledge" / "阅读说明.md").exists()


def test_sync_writes_index_manifest(library: Path, tmp_path: Path):
    working = tmp_path / "work"
    file_utils.sync_knowledge_to_project(str(working))

    manifest = working / "knowledge" / "_INDEX.md"
    assert manifest.exists()
    text = manifest.read_text(encoding="utf-8")
    assert "legal/contracts" in text
    assert "NDA模板.docx" in text


def test_sync_is_idempotent(library: Path, tmp_path: Path):
    working = tmp_path / "work"
    file_utils.sync_knowledge_to_project(str(working))

    copied: list[str] = []
    lock = threading.Lock()
    original = file_utils._copy_knowledge_file

    def counting(pair):
        with lock:
            copied.append(str(pair[1]))
        return original(pair)

    file_utils._copy_knowledge_file = counting
    try:
        file_utils.sync_knowledge_to_project(str(working))
    finally:
        file_utils._copy_knowledge_file = original

    assert copied == []


def test_sync_updates_only_changed_file(library: Path, tmp_path: Path):
    working = tmp_path / "work"
    file_utils.sync_knowledge_to_project(str(working))

    target = library / "hr" / "考勤办法.pdf"
    future = time.time() + 60
    target.write_text("attendance v2")
    os.utime(target, (future, future))

    copied: list[str] = []
    original = file_utils._copy_knowledge_file

    def counting(pair):
        copied.append(pair[0].name)
        return original(pair)

    file_utils._copy_knowledge_file = counting
    try:
        file_utils.sync_knowledge_to_project(str(working))
    finally:
        file_utils._copy_knowledge_file = original

    assert copied == ["考勤办法.pdf"]
    assert (working / "knowledge" / "hr" / "考勤办法.pdf").read_text() == (
        "attendance v2"
    )


def test_index_describes_topics_without_file_names(library: Path):
    index = file_utils.build_knowledge_index()

    assert "4 files" in index
    assert "knowledge/hr/" in index
    assert "knowledge/legal/" in index
    assert "内推制度.docx" not in index


def test_index_keeps_constant_size_as_files_grow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "growing"
    (source / "hr").mkdir(parents=True)
    monkeypatch.setattr(
        file_utils, "resolve_knowledge_source", lambda: source
    )

    (source / "hr" / "a.md").write_text("x")
    small = file_utils.build_knowledge_index()

    for i in range(200):
        (source / "hr" / f"f{i}.md").write_text("x")
    large = file_utils.build_knowledge_index()

    assert len(large.splitlines()) == len(small.splitlines())
    assert "201 files" in large


def test_index_caps_topics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "wide"
    for department in range(30):
        folder = source / f"dept{department:02d}"
        folder.mkdir(parents=True)
        (folder / "file.md").write_text("x")
    monkeypatch.setattr(
        file_utils, "resolve_knowledge_source", lambda: source
    )

    index = file_utils.build_knowledge_index(max_topics=10)

    assert "and 20 more top-level areas" in index
    assert len(index.splitlines()) == 12


def test_index_is_empty_without_library(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        file_utils, "resolve_knowledge_source", lambda: None
    )

    assert file_utils.build_knowledge_index() == ""


def test_router_hints_include_nested_files(library: Path):
    hints = Workforce._reference_file_hints()

    assert "nda模板.docx" in hints
    assert "legal/contracts/nda模板.docx" in hints
    assert "内推制度" in hints


def test_nested_file_read_is_routed_to_knowledge(library: Path):
    from camel.societies.workforce.utils import (
        TaskAssignment,
        TaskAssignResult,
    )
    from camel.tasks.task import Task

    workforce = object.__new__(Workforce)
    workforce.api_task_id = "project-1"
    workforce._children = [
        SimpleNamespace(
            node_id="node_document",
            worker=SimpleNamespace(agent_name="document_agent"),
        ),
        SimpleNamespace(
            node_id="node_knowledge",
            worker=SimpleNamespace(agent_name="knowledge_agent"),
        ),
    ]
    task = Task(
        content="读一下 legal/contracts/NDA模板.docx 里的保密期限",
        id="task-nested",
    )
    assigned = TaskAssignResult(
        assignments=[
            TaskAssignment(task_id=task.id, assignee_id="node_document")
        ]
    )

    corrected = workforce._correct_reference_assignments([task], assigned)

    assert corrected.assignments[0].assignee_id == "node_knowledge"


def test_decompose_notice_carries_inventory(library: Path):
    notice = build_knowledge_decompose_notice(
        file_utils.build_knowledge_index()
    )

    assert "knowledge/legal/" in notice
    assert "NEVER merge" in notice
    assert "Never invent a file name" in notice


def test_decompose_notice_degrades_without_library():
    notice = build_knowledge_decompose_notice("")

    assert "No reference library is configured" in notice
    assert "NEVER merge" in notice


def test_system_prompt_handles_scans_and_index():
    assert "_INDEX.md" in KNOWLEDGE_SYS_PROMPT
    assert "scan" in KNOWLEDGE_SYS_PROMPT.lower()


def _write_docx(path: Path, text: str) -> None:
    import zipfile

    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "word/document.xml",
            "<w:document><w:body><w:p><w:r>"
            f"<w:t>{text}</w:t>"
            "</w:r></w:p></w:body></w:document>",
        )


def test_preview_is_extracted_from_docx(tmp_path: Path):
    target = tmp_path / "内推制度.docx"
    _write_docx(target, "所有岗位均可参加内推，简历优先推荐")

    preview = file_utils.summarize_knowledge_file(target)

    assert "所有岗位均可参加内推" in preview


def test_preview_drops_repeated_title(tmp_path: Path):
    target = tmp_path / "内推制度.docx"
    _write_docx(target, "内推制度 问答：所有岗位均可参加内推")

    entry = file_utils._format_file_entry(
        "内推制度.docx",
        file_utils.summarize_knowledge_file(target),
        80,
    )

    assert entry.count("内推制度") == 1
    assert "问答" in entry


def test_preview_absent_for_binary_without_text(tmp_path: Path):
    target = tmp_path / "截图.png"
    target.write_bytes(b"\x89PNG\r\n")

    assert file_utils.summarize_knowledge_file(target) == ""


def test_digest_skipped_above_file_threshold(tmp_path: Path):
    source = tmp_path / "many"
    source.mkdir()
    for i in range(5):
        (source / f"f{i}.md").write_text("x")

    assert file_utils.build_knowledge_digest(source, max_files=3) == {}
    assert len(file_utils.build_knowledge_digest(source, max_files=10)) == 5


def test_manifest_marks_unreadable_files(library: Path, tmp_path: Path):
    (library / "扫描件.png").write_bytes(b"\x89PNG\r\n")
    working = tmp_path / "work"

    file_utils.sync_knowledge_to_project(str(working))

    text = (working / "knowledge" / "_INDEX.md").read_text(encoding="utf-8")
    assert "扫描件.png — (no extractable text)" in text
    assert "内推制度.docx —" in text
