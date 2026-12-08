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
"""Semantic search tool for the Knowledge Agent.

The tool is exposed only when an embedding endpoint is configured. When it is
missing the agent keeps working through the file listing, so the absence of this
toolkit is a supported state, not a degraded error.
"""

import logging
import time

from camel.toolkits.function_tool import FunctionTool

from app.agent.toolkit.abstract_toolkit import AbstractToolkit
from app.service.task import Agents
from app.utils.knowledge_index import DEFAULT_TOP_K, KnowledgeIndex

logger = logging.getLogger(__name__)

#: How long a query waits for a first-time index build before giving up.
BUILD_WAIT_SECONDS = 20.0


class KnowledgeSearchToolkit(AbstractToolkit):
    agent_name: str = Agents.knowledge_agent

    def __init__(self, api_task_id: str, index: KnowledgeIndex | None) -> None:
        self.api_task_id = api_task_id
        self._index = index

    def search_knowledge(self, query: str, top_k: int = DEFAULT_TOP_K) -> str:
        """Find the passages of the knowledge base that answer a question.

        Use this before opening files: it matches by meaning, so it finds the
        right document even when the question uses different words than the
        source. The result lists the source file for every excerpt, which you
        must open before quoting anything as complete.

        Args:
            query (str): The question or topic to look up, in natural language.
            top_k (int): How many excerpts to return, from 1 to 10.

        Returns:
            Numbered excerpts with their source file paths, or a message
            explaining that no match was found.
        """
        text = (query or "").strip()
        if not text:
            return "Error: query cannot be empty."

        if self._index is None:
            return (
                "Semantic search is not available in this run. Read "
                "`_INDEX.md` and open the relevant files instead."
            )

        budget = min(max(int(top_k or DEFAULT_TOP_K), 1), 10)
        self._await_build()
        try:
            return self._index.render(text, top_k=budget)
        except Exception as e:
            logger.warning("Knowledge search failed: %s", e, exc_info=True)
            return (
                f"Semantic search failed ({e}). Read `_INDEX.md` and open the "
                "relevant files instead."
            )

    def _await_build(self) -> None:
        """Give a first-time build a short window, then answer with what exists."""
        deadline = time.time() + BUILD_WAIT_SECONDS
        while (
            self._index is not None
            and self._index.state == "building"
            and time.time() < deadline
        ):
            time.sleep(0.5)

    def get_tools(self) -> list[FunctionTool]:
        return [FunctionTool(self.search_knowledge)]
