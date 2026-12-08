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
import asyncio
import platform
from pathlib import Path

from camel.messages import BaseMessage
from camel.toolkits import ToolkitMessageIntegration

from app.agent.agent_model import agent_model
from app.agent.listen_chat_agent import logger
from app.agent.prompt import (
    KNOWLEDGE_SEARCH_GUIDANCE,
    KNOWLEDGE_SYS_PROMPT,
    append_connected_app_mcp_notice,
)
from app.agent.toolkit.file_write_toolkit import FileToolkit
from app.agent.toolkit.human_toolkit import HumanToolkit
from app.agent.toolkit.knowledge_search_toolkit import KnowledgeSearchToolkit
from app.agent.toolkit.markitdown_toolkit import MarkItDownToolkit
from app.agent.toolkit.memory_toolkit import add_memory_tools
from app.agent.toolkit.note_taking_toolkit import NoteTakingToolkit
from app.agent.toolkit.search_toolkit import SearchToolkit
from app.agent.toolkit.terminal_toolkit import TerminalToolkit
from app.agent.utils import agent_current_time
from app.hands.interface import IHands
from app.model.chat import Chat
from app.service.task import Agents
from app.utils.file_utils import (
    KNOWLEDGE_DIR_NAME,
    get_working_directory,
    resolve_knowledge_source,
    sync_knowledge_to_project,
)
from app.utils.knowledge_index import KnowledgeIndex

# Ingestion outlives the agent factory call, so the task must be referenced or
# it can be garbage collected mid-build.
_BACKGROUND_BUILDS: set[asyncio.Task] = set()


def _start_index_build(index: KnowledgeIndex) -> None:
    """Embed the knowledge base in a worker thread, off the run's critical path."""
    task = asyncio.create_task(asyncio.to_thread(index.ensure))
    _BACKGROUND_BUILDS.add(task)
    task.add_done_callback(_BACKGROUND_BUILDS.discard)


async def knowledge_agent(
    options: Chat,
    hands: IHands | None = None,
):
    """Build the read-only knowledge base worker.

    This worker answers questions from the project knowledge base and never
    writes deliverables; document production stays with the document agent.
    RemoteSubAgent is deliberately not attached: a remote sandbox cannot read
    the local knowledge files, so routing knowledge work there would produce
    unsupported answers.
    """
    working_directory = get_working_directory(options)
    logger.info(
        f"Creating knowledge agent for project: {options.project_id} "
        f"in directory: {working_directory}"
    )

    # A classified library can hold hundreds of files, so the first mirror is
    # real I/O. Keep it off the event loop; later runs only copy changes.
    synced_directory = await asyncio.to_thread(
        sync_knowledge_to_project, working_directory
    )
    knowledge_directory = synced_directory or str(
        Path(working_directory) / KNOWLEDGE_DIR_NAME
    )

    # Semantic recall is optional by design: without an embedding endpoint the
    # worker still answers from the file listing, so a missing key must never
    # stop the agent from being created.
    # Index the stable source, not the per-task mirror: the mirror is recreated
    # for every run, which would invalidate the cache and re-embed everything.
    index_root = resolve_knowledge_source() or Path(knowledge_directory)
    knowledge_index = KnowledgeIndex.build(str(index_root), options)
    if knowledge_index is not None:
        _start_index_build(knowledge_index)

    message_integration = ToolkitMessageIntegration(
        message_handler=HumanToolkit(
            options.project_id, Agents.knowledge_agent
        ).send_message_to_user
    )
    file_write_toolkit = FileToolkit(
        options.project_id, working_directory=working_directory
    )
    mark_it_down_toolkit = MarkItDownToolkit(options.project_id)
    mark_it_down_toolkit = message_integration.register_toolkits(
        mark_it_down_toolkit
    )
    note_toolkit = NoteTakingToolkit(
        options.project_id,
        Agents.knowledge_agent,
        working_directory=working_directory,
    )
    note_toolkit = message_integration.register_toolkits(note_toolkit)

    tools = [
        *file_write_toolkit.get_tools(),
        *HumanToolkit.get_can_use_tools(
            options.project_id, Agents.knowledge_agent
        ),
        *mark_it_down_toolkit.get_tools(),
        *note_toolkit.get_tools(),
    ]
    tool_names = [
        FileToolkit.toolkit_name(),
        HumanToolkit.toolkit_name(),
        MarkItDownToolkit.toolkit_name(),
        NoteTakingToolkit.toolkit_name(),
    ]

    if hands is None or hands.can_execute_terminal():
        terminal_toolkit = TerminalToolkit(
            options.project_id,
            Agents.knowledge_agent,
            working_directory=working_directory,
            safe_mode=True,
            clone_current_env=True,
        )
        terminal_toolkit = message_integration.register_toolkits(
            terminal_toolkit
        )
        tools.extend(terminal_toolkit.get_tools())
        tool_names.append(TerminalToolkit.toolkit_name())

    search_tools = SearchToolkit.get_can_use_tools(
        options.project_id, agent_name=Agents.knowledge_agent
    )
    if search_tools:
        search_tools = message_integration.register_functions(search_tools)
        tools.extend(search_tools)
        tool_names.append(SearchToolkit.toolkit_name())

    search_guidance = ""
    if knowledge_index is not None:
        knowledge_search = KnowledgeSearchToolkit(
            options.project_id, knowledge_index
        )
        tools.extend(knowledge_search.get_tools())
        tool_names.append(KnowledgeSearchToolkit.toolkit_name())
        search_guidance = KNOWLEDGE_SEARCH_GUIDANCE

    add_memory_tools(
        tools=tools,
        tool_names=tool_names,
        api_task_id=options.project_id,
        agent_name=Agents.knowledge_agent,
    )
    system_message = KNOWLEDGE_SYS_PROMPT.format(
        knowledge_directory=knowledge_directory,
        search_guidance=search_guidance,
        platform_system=platform.system(),
        platform_machine=platform.machine(),
        working_directory=working_directory,
        now_str=agent_current_time(options),
    )
    system_message = append_connected_app_mcp_notice(system_message)

    return agent_model(
        Agents.knowledge_agent,
        BaseMessage.make_assistant_message(
            role_name="Knowledge Agent",
            content=system_message,
        ),
        options,
        tools,
        tool_names=tool_names,
    )
