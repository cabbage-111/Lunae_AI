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

from types import SimpleNamespace

from camel.societies.workforce.utils import (
    TaskAssignment,
    TaskAssignResult,
)
from camel.tasks.task import Task

from app.service.task import Agents
from app.utils.workforce import Workforce

KNOWLEDGE_NODE = "node_knowledge"
DOCUMENT_NODE = "node_document"


def _build_workforce() -> Workforce:
    workforce = object.__new__(Workforce)
    workforce.api_task_id = "project-1"
    workforce._children = [
        SimpleNamespace(
            node_id=DOCUMENT_NODE,
            worker=SimpleNamespace(agent_name=Agents.document_agent),
        ),
        SimpleNamespace(
            node_id=KNOWLEDGE_NODE,
            worker=SimpleNamespace(agent_name=Agents.knowledge_agent),
        ),
    ]
    return workforce


def _assign(task_id: str, assignee_id: str) -> TaskAssignResult:
    return TaskAssignResult(
        assignments=[
            TaskAssignment(task_id=task_id, assignee_id=assignee_id)
        ]
    )


def test_reference_read_is_moved_to_knowledge_worker():
    workforce = _build_workforce()
    task = Task(
        content="读一下 关于内推——通用.docx 里关于报销的规定",
        id="task-1",
    )

    corrected = workforce._correct_reference_assignments(
        [task], _assign(task.id, DOCUMENT_NODE)
    )

    assert corrected.assignments[0].assignee_id == KNOWLEDGE_NODE


def test_deliverable_request_keeps_document_worker():
    workforce = _build_workforce()
    task = Task(
        content="根据 关于内推——通用.docx 生成一份说明文档",
        id="task-2",
    )

    corrected = workforce._correct_reference_assignments(
        [task], _assign(task.id, DOCUMENT_NODE)
    )

    assert corrected.assignments[0].assignee_id == DOCUMENT_NODE


def test_task_without_reference_file_is_untouched():
    workforce = _build_workforce()
    task = Task(content="帮我调研一下竞品定价策略", id="task-3")

    corrected = workforce._correct_reference_assignments(
        [task], _assign(task.id, DOCUMENT_NODE)
    )

    assert corrected.assignments[0].assignee_id == DOCUMENT_NODE


def test_already_knowledge_assigned_task_is_untouched():
    workforce = _build_workforce()
    task = Task(content="读一下 关于内推——通用.docx", id="task-4")

    corrected = workforce._correct_reference_assignments(
        [task], _assign(task.id, KNOWLEDGE_NODE)
    )

    assert corrected.assignments[0].assignee_id == KNOWLEDGE_NODE


def test_no_knowledge_worker_leaves_assignments_unchanged():
    workforce = object.__new__(Workforce)
    workforce.api_task_id = "project-1"
    workforce._children = [
        SimpleNamespace(
            node_id=DOCUMENT_NODE,
            worker=SimpleNamespace(agent_name=Agents.document_agent),
        ),
    ]
    task = Task(content="读一下 关于内推——通用.docx", id="task-5")

    corrected = workforce._correct_reference_assignments(
        [task], _assign(task.id, DOCUMENT_NODE)
    )

    assert corrected.assignments[0].assignee_id == DOCUMENT_NODE
