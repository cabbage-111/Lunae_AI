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

from datetime import datetime
from enum import IntEnum, StrEnum

from pydantic import BaseModel, computed_field
from sqlalchemy import Integer
from sqlalchemy_utils import ChoiceType
from sqlmodel import Column, Field, SmallInteger

from app.core.environment import env
from app.model.abstract.model import AbstractModel, DefaultTimes


class ModelType(StrEnum):
    gpt4_1 = "gpt-4.1"
    gpt4_mini = "gpt-4.1-mini"
    gpt5_4 = "gpt-5.4"
    gemini_3_5_flash = "gemini-3.5-flash"
    gemini_3_pro = "gemini-3-pro-preview"
    minimax_m2_5 = "minimax_m2_5"


class KeyStatus(IntEnum):
    active = 1
    expired = 0
    disabled = -1
    revoked = -2


class Key(AbstractModel, DefaultTimes, table=True):
    """A platform-issued model credential.

    `value` is what the desktop holds. `inner_key` is the LiteLLM-side identity
    used for admin calls (update / info / delete), so a leaked client value can
    be revoked without touching database rows by hand.

    The four lifecycle columns below are the only authority on whether a
    credential still works. They are written exclusively by
    `KeyService.issue` / `KeyService.renew`, which run server-side after a
    balance and account-status check. The client cannot extend any of them.
    """

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    value: str = Field(max_length=255, index=True)
    inner_key: str = Field(default="", max_length=255)  # litellm内部存储的key
    status: KeyStatus = Field(sa_column=Column(ChoiceType(KeyStatus, SmallInteger())))
    channel: str = Field(
        default="litellm",
        max_length=32,
        description="签发渠道：litellm 为真实代理凭据，local 为本地占位（不可用于推理）。",
    )

    # --- 云端签发控制（桌面端不可信） ---
    expires_at: datetime | None = Field(
        default=None,
        index=True,
        description="凭据到期时间。客户端不能延长，只能向云端续期。",
    )
    budget_credits: int = Field(
        default=0,
        sa_column=Column(Integer, server_default="0"),
        description="本次签发授予的额度上限（credits），续期时按当前余额重算。",
    )
    spent_credits: int = Field(
        default=0,
        sa_column=Column(Integer, server_default="0"),
        description="本次签发周期内已上报消耗（credits）。",
    )
    period_started_at: datetime | None = Field(default=None, description="当前额度周期起点")
    last_renewed_at: datetime | None = Field(default=None, description="最近一次续期时间")
    revoked_at: datetime | None = Field(default=None, description="吊销时间，非空即不可再用")

    def is_live(self, now: datetime | None = None) -> bool:
        """Server-side truth for 'this credential may still be used'."""
        moment = now or datetime.now()
        if self.status != KeyStatus.active or self.revoked_at is not None:
            return False
        return self.expires_at is not None and self.expires_at > moment

    def remaining_credits(self) -> int:
        return max(self.budget_credits - self.spent_credits, 0)


class KeyOut(BaseModel):
    warning_code: str | None = None
    warning_text: str | None = None
    value: str

    @computed_field(return_type=str)
    def api_url(self):
        # Was env_not_empty: a local build without a LiteLLM proxy crashed on
        # serialization instead of simply reporting "no platform endpoint".
        return env("litellm_url") or ""


class KeyCredentialOut(BaseModel):
    """What a renew/issue call hands back to the desktop."""

    key_id: int
    value: str
    api_url: str
    status: str
    expires_at: datetime
    budget_credits: int
    spent_credits: int
    remaining_credits: int
    # True when the credential cannot be used for inference yet (e.g. local
    # dev mint); the desktop must not treat it as a platform entitlement.
    channel: str = "litellm"


class KeyUsageIn(BaseModel):
    """One metered turn reported by the desktop.

    `report_id` is the client-side idempotency key: a retried batch must not
    charge twice. Credits are computed server-side from tokens — never trusted
    from the client, because a local sqlite can be edited.
    """

    report_id: str = Field(min_length=8, max_length=64)
    model: str = Field(default="", max_length=128)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    task_id: str = Field(default="", max_length=128)
    key_id: int | None = None


class KeyUsageBatchIn(BaseModel):
    reports: list[KeyUsageIn] = Field(min_length=1, max_length=100)


class KeyUsageOut(BaseModel):
    accepted: int
    duplicates: int
    charged_credits: int
    remaining_credits: int
    budget_exhausted: bool


class KeyCurrentOut(BaseModel):
    credential: KeyCredentialOut | None = None
    remaining_credits: int


class KeyRevokeOut(BaseModel):
    revoked: bool


class QuotaBalanceOut(BaseModel):
    """Everything a desktop needs to render "what do I have left".

    Echoing the pricing knobs is deliberate: the client must display the
    server's rate, never a locally assumed one.
    """

    credits: int
    key_ttl_hours: int
    credit_per_1k_tokens: float
