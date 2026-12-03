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
# ========= Copyright 2025-2026 @ Eigent.ai All Rights Reserved.

from sqlalchemy import Integer, UniqueConstraint
from sqlmodel import Column, Field

from app.model.abstract.model import AbstractModel, DefaultTimes


class KeyUsageReport(AbstractModel, DefaultTimes, table=True):
    """Server-side record of one metered turn reported by a desktop.

    Why a table instead of just writing `UserCreditsRecord`: the desktop may
    retry a batch after a timeout. `UserCreditsRecord.consume_credits` dedupes
    by an int `source_id`, which cannot carry a client UUID without collisions,
    so ownership of "did we already charge this" lives here on a unique
    (user_id, report_id) pair and the ledger row is derived from it.
    """

    __table_args__ = (
        UniqueConstraint("user_id", "report_id", name="uq_key_usage_report_user_report"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    # Not a hard FK: the credential row may be physically removed when an
    # account is closed, while the usage audit trail must survive it.
    key_id: int = Field(default=0, index=True, description="签发该请求的 key.id，0 表示未知")
    report_id: str = Field(max_length=64, index=True, description="客户端幂等键")
    model: str = Field(default="", max_length=128)
    prompt_tokens: int = Field(default=0, sa_column=Column(Integer, server_default="0"))
    completion_tokens: int = Field(default=0, sa_column=Column(Integer, server_default="0"))
    credits: int = Field(default=0, sa_column=Column(Integer, server_default="0"))
    task_id: str = Field(default="", max_length=128)
    remark: str = Field(default="", max_length=255)
