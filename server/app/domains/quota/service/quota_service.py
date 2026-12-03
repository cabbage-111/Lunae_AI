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

"""Credit balance and usage settlement.

The whole point of this module is that the balance is computed and enforced
here, on the server. A desktop holds a local sqlite copy of its own counters;
that copy is display-only and must never decide whether a request is allowed.
"""

from __future__ import annotations

import hashlib
import logging
import math
from datetime import datetime

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select

from app.core.database import session_make
from app.core.environment import env
from app.model.user.key import Key, KeyUsageIn, KeyUsageOut
from app.model.user.key_usage_report import KeyUsageReport
from app.model.user.user_credits_record import CreditsChannel, UserCreditsRecord

logger = logging.getLogger("quota_service")

# Credits charged per 1K tokens (prompt + completion). Overridable per
# deployment because a subsidised plan and a cost-recovery plan cannot share a
# number.
DEFAULT_CREDIT_PER_1K_TOKENS = 10.0
# A report that claims zero tokens still costs something, otherwise "report
# zeros" becomes a free-usage exploit.
MIN_CHARGE_CREDITS = 1
# LiteLLM's max_budget is USD. Credits are ours. One of them has to be the
# conversion point, so it lives here behind a named env var.
DEFAULT_CREDITS_PER_USD = 1000.0


class QuotaService:
    @staticmethod
    def credit_rate() -> float:
        raw = env("quota_credit_per_1k_tokens")
        try:
            rate = float(raw) if raw is not None else DEFAULT_CREDIT_PER_1K_TOKENS
        except (TypeError, ValueError):
            rate = DEFAULT_CREDIT_PER_1K_TOKENS
        return rate if rate > 0 else DEFAULT_CREDIT_PER_1K_TOKENS

    @staticmethod
    def _credits_per_usd() -> float | None:
        raw = env("quota_credits_per_usd")
        if raw is None or str(raw).strip() == "":
            return DEFAULT_CREDITS_PER_USD
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return DEFAULT_CREDITS_PER_USD
        return value if value > 0 else None

    @staticmethod
    def credits_for_tokens(prompt_tokens: int, completion_tokens: int) -> int:
        """Convert reported tokens into credits. Server-side only."""
        tokens = max(int(prompt_tokens), 0) + max(int(completion_tokens), 0)
        if tokens <= 0:
            return MIN_CHARGE_CREDITS
        raw = tokens / 1000.0 * QuotaService.credit_rate()
        return max(int(math.ceil(raw)), MIN_CHARGE_CREDITS)

    @staticmethod
    def credits_to_usd(credits: int) -> float | None:
        """Translate a credit ceiling into LiteLLM's USD budget."""
        rate = QuotaService._credits_per_usd()
        if not rate or credits <= 0:
            return None
        return credits / rate

    @staticmethod
    def remaining_credits(user_id: int) -> int:
        """Spendable credits right now.

        Every non-`consume` ledger row contributes `amount - balance`; expired
        grants and already-exhausted grants contribute nothing. `used` is the
        coarse flag, `expire_at` the fine one — both are honoured because
        historical rows only ever set one of them.
        """
        now = datetime.now()
        with session_make() as session:
            statement = (
                select(func.coalesce(func.sum(UserCreditsRecord.amount - UserCreditsRecord.balance), 0))
                .where(UserCreditsRecord.user_id == user_id)
                .where(UserCreditsRecord.channel != CreditsChannel.consume)
                .where(col(UserCreditsRecord.used).is_(False))
                .where(
                    (col(UserCreditsRecord.expire_at).is_(None))
                    | (col(UserCreditsRecord.expire_at) > now)
                )
            )
            total = session.exec(statement).first()
        return max(int(total or 0), 0)

    @staticmethod
    def _source_id(user_id: int, report_id: str) -> int:
        """Stable positive int for the ledger's dedupe column.

        `UserCreditsRecord.source_id` is a 32-bit Integer, so a client UUID is
        folded into 31 bits. Collisions are tolerable here because true
        idempotency is owned by the unique (user_id, report_id) row; this value
        only has to be stable for the same report.
        """
        digest = hashlib.sha256(f"{user_id}:{report_id}".encode("utf-8")).hexdigest()
        return int(digest[:8], 16) & 0x7FFFFFFF

    @classmethod
    def settle(cls, user_id: int, reports: list[KeyUsageIn], key: Key | None) -> KeyUsageOut:
        """Charge reported usage and return the post-settlement balance.

        Partial charging is deliberate: when the balance runs out mid-batch we
        charge what exists, mark the batch exhausted, and let the caller block
        the credential. Refusing the whole batch would discard work the user
        already consumed and still leave the balance untouched.
        """
        accepted = 0
        duplicates = 0
        charged = 0
        exhausted = False
        key_id = key.id if key and key.id else 0

        for report in reports:
            credits = cls.credits_for_tokens(report.prompt_tokens, report.completion_tokens)
            available = cls.remaining_credits(user_id)
            if available <= 0:
                exhausted = True
                break
            charge = min(credits, available)
            if charge < credits:
                exhausted = True

            with session_make() as session:
                record = KeyUsageReport(
                    user_id=user_id,
                    key_id=key_id,
                    report_id=report.report_id,
                    model=report.model,
                    prompt_tokens=report.prompt_tokens,
                    completion_tokens=report.completion_tokens,
                    credits=charge,
                    task_id=report.task_id,
                    remark=f"settled {charge}/{credits} credits",
                )
                session.add(record)
                try:
                    session.commit()
                except IntegrityError:
                    session.rollback()
                    duplicates += 1
                    continue

                try:
                    UserCreditsRecord.consume_credits(
                        user_id=user_id,
                        amount=charge,
                        session=session,
                        source_id=cls._source_id(user_id, report.report_id),
                        remark=f"usage {report.model or 'unknown'} ({report.prompt_tokens}+{report.completion_tokens} tok)",
                    )
                except Exception as exc:  # noqa: BLE001 - ledger guard
                    logger.error(
                        "credit consumption failed after usage report insert",
                        extra={"user_id": user_id, "report_id": report.report_id, "error": str(exc)},
                    )
                    session.rollback()
                    raise

            accepted += 1
            charged += charge

        if key and key.id and charged:
            with session_make() as session:
                fresh = session.get(Key, key.id)
                if fresh:
                    fresh.spent_credits = (fresh.spent_credits or 0) + charged
                    session.add(fresh)
                    session.commit()

        return KeyUsageOut(
            accepted=accepted,
            duplicates=duplicates,
            charged_credits=charged,
            remaining_credits=cls.remaining_credits(user_id),
            budget_exhausted=exhausted,
        )
