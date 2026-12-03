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

"""Issue, renew and revoke platform credentials.

Shape of the contract:

* `issue` mints a credential only when the account is in good standing and has
  spendable credits. A live credential is reused, so a desktop that restarts
  four times a day does not mint four keys.
* `renew` is the gate. It re-reads the balance **and** the account status every
  time, because a locally cached "still valid" is exactly what a modified
  desktop would claim. No balance, no new expiry.
* `revoke` is idempotent and always best-effort against LiteLLM: a credential
  must die in our database even when the proxy is unreachable.
"""

from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta

from sqlmodel import col, select

from app.core.database import session_make
from app.core.environment import env
from app.domains.quota.service.litellm_client import (
    LitellmError,
    LitellmKeyClient,
    LitellmNotConfigured,
)
from app.domains.quota.service.quota_service import QuotaService
from app.model.user.key import Key, KeyStatus
from app.model.user.user import Status, User

logger = logging.getLogger("key_service")

DEFAULT_TTL_HOURS = 24
LOCAL_KEY_PREFIX = "sk-quota-local-"


class KeyService:
    # --- configuration ---------------------------------------------------

    @staticmethod
    def _ttl() -> timedelta:
        raw = env("quota_key_ttl_hours")
        try:
            hours = float(raw) if raw is not None else DEFAULT_TTL_HOURS
        except (TypeError, ValueError):
            hours = DEFAULT_TTL_HOURS
        # Clamp: a multi-day credential defeats the point of renewal, and a
        # sub-hour one turns every task start into a renewal storm.
        hours = min(max(hours, 1.0), 72.0)
        return timedelta(hours=hours)

    @staticmethod
    def _local_keys_allowed() -> bool:
        return str(env("quota_allow_local_keys", "")).strip().lower() in {"1", "true", "yes"}

    @staticmethod
    def _alias(user_id: int) -> str:
        return f"eigent-u{user_id}"

    # --- persistence -----------------------------------------------------

    @staticmethod
    def _latest_key(user_id: int, *, include_revoked: bool = False) -> Key | None:
        with session_make() as session:
            statement = (
                select(Key)
                .where(Key.user_id == user_id, Key.no_delete())
                .order_by(col(Key.id).desc())
            )
            if not include_revoked:
                statement = statement.where(Key.status != KeyStatus.revoked)
            return session.exec(statement).first()

    @staticmethod
    def _load_user(user_id: int) -> User | None:
        with session_make() as session:
            return session.get(User, user_id)

    # --- minting ---------------------------------------------------------

    @classmethod
    async def _mint(cls, user_id: int, budget_credits: int) -> tuple[str, str, str]:
        """Return (value, inner_key, channel).

        Raises `LitellmNotConfigured` when no proxy exists and local minting is
        disabled — the caller turns that into a 503 rather than inventing a
        credential that cannot be revoked.
        """
        ttl = cls._ttl()
        expires_at = datetime.now() + ttl
        try:
            client = LitellmKeyClient.from_env()
        except LitellmNotConfigured:
            if not cls._local_keys_allowed():
                raise
            logger.warning(
                "Minting a local placeholder key: no litellm_url, quota_allow_local_keys enabled",
                extra={"user_id": user_id},
            )
            value = f"{LOCAL_KEY_PREFIX}{user_id}-{secrets.token_urlsafe(24)}"
            return value, "", "local"

        data = await client.generate(
            user_id=user_id,
            alias=cls._alias(user_id),
            expires_at=expires_at,
            max_budget=QuotaService.credits_to_usd(budget_credits),
        )
        return data["key"], data["token"], "litellm"

    # --- public operations ----------------------------------------------

    @classmethod
    async def issue(cls, user_id: int) -> dict:
        user = cls._load_user(user_id)
        if not user:
            return {"success": False, "error_code": "USER_NOT_FOUND"}
        if user.status == Status.Block:
            return {"success": False, "error_code": "ACCOUNT_BLOCKED"}

        live = cls._latest_key(user_id)
        if live and live.is_live():
            return {"success": True, "credential": cls._payload(live)}

        remaining = QuotaService.remaining_credits(user_id)
        if remaining <= 0:
            return {"success": False, "error_code": "QUOTA_EXHAUSTED"}

        try:
            minted = await cls._mint(user_id, remaining)
        except LitellmNotConfigured:
            return {"success": False, "error_code": "LITELLM_NOT_CONFIGURED"}
        except LitellmError as exc:
            logger.error("key mint failed", extra={"user_id": user_id, "error": str(exc)})
            return {"success": False, "error_code": "LITELLM_UNAVAILABLE"}

        value, inner_key, channel = minted
        now = datetime.now()

        with session_make() as session:
            # Retire the previous credential so the table never holds two live
            # values for one account.
            previous = session.exec(
                select(Key).where(
                    Key.user_id == user_id,
                    Key.no_delete(),
                    Key.status == KeyStatus.active,
                )
            ).all()
            superseded = [row.inner_key or row.value for row in previous if row.channel == "litellm"]
            for row in previous:
                row.status = KeyStatus.expired
                session.add(row)

            key = Key(
                user_id=user_id,
                value=value,
                inner_key=inner_key,
                status=KeyStatus.active,
                channel=channel,
                expires_at=now + cls._ttl(),
                budget_credits=remaining,
                spent_credits=0,
                period_started_at=now,
                last_renewed_at=now,
            )
            session.add(key)
            session.commit()
            session.refresh(key)
            payload = cls._payload(key)

        # A superseded row marked `expired` locally is only a claim. Delete it
        # upstream too, otherwise a legacy row with no `expires_at` would leave
        # a working credential in the proxy that our database calls dead.
        await cls._delete_upstream(user_id, superseded)

        logger.info(
            "credential issued",
            extra={"user_id": user_id, "key_id": payload["key_id"], "channel": channel, "budget": remaining},
        )
        return {"success": True, "credential": payload}

    @classmethod
    async def renew(cls, user_id: int) -> dict:
        """Extend the 24h clock, or refuse and shut the credential down."""
        user = cls._load_user(user_id)
        if not user:
            return {"success": False, "error_code": "USER_NOT_FOUND"}
        if user.status == Status.Block:
            await cls._shutdown(user_id, reason="account blocked")
            return {"success": False, "error_code": "ACCOUNT_BLOCKED"}

        key = cls._latest_key(user_id)
        if key is None:
            return await cls.issue(user_id)

        remaining = QuotaService.remaining_credits(user_id)
        if remaining <= 0:
            await cls._shutdown(user_id, reason="credits exhausted")
            return {"success": False, "error_code": "QUOTA_EXHAUSTED"}

        now = datetime.now()
        new_expiry = now + cls._ttl()
        if key.channel == "litellm":
            try:
                client = LitellmKeyClient.from_env()
                await client.update(
                    key=key.inner_key or key.value,
                    expires_at=new_expiry,
                    max_budget=QuotaService.credits_to_usd(remaining),
                    blocked=False,
                )
            except LitellmNotConfigured:
                return {"success": False, "error_code": "LITELLM_NOT_CONFIGURED"}
            except LitellmError as exc:
                # Do not extend our own clock when the proxy refused: the two
                # would disagree and the desktop would hold a dead credential
                # that our database calls valid.
                logger.error("key renewal rejected by litellm", extra={"user_id": user_id, "error": str(exc)})
                return {"success": False, "error_code": "LITELLM_UNAVAILABLE"}

        with session_make() as session:
            fresh = session.get(Key, key.id)
            if not fresh:
                return {"success": False, "error_code": "KEY_NOT_FOUND"}
            fresh.status = KeyStatus.active
            fresh.expires_at = new_expiry
            fresh.last_renewed_at = now
            fresh.revoked_at = None
            fresh.budget_credits = remaining
            # A new period starts a new ceiling; `spent_credits` tracks the
            # period, not the credential's lifetime.
            fresh.spent_credits = 0
            fresh.period_started_at = fresh.period_started_at or now
            session.add(fresh)
            session.commit()
            session.refresh(fresh)
            payload = cls._payload(fresh)

        logger.info("credential renewed", extra={"user_id": user_id, "key_id": payload["key_id"], "budget": remaining})
        return {"success": True, "credential": payload}

    @classmethod
    async def _shutdown(cls, user_id: int, *, reason: str) -> None:
        """Mark the live credential dead, locally first, proxy second."""
        key = cls._latest_key(user_id)
        if key is None:
            return
        now = datetime.now()
        with session_make() as session:
            fresh = session.get(Key, key.id)
            if fresh:
                fresh.status = KeyStatus.revoked
                fresh.revoked_at = now
                session.add(fresh)
                session.commit()

        if key.channel == "litellm":
            try:
                client = LitellmKeyClient.from_env()
                await client.update(key=key.inner_key or key.value, blocked=True)
            except LitellmError as exc:
                # Local revocation already took effect; the proxy side is a
                # second lock, and a missed one is logged for follow-up.
                logger.error(
                    "failed to block credential upstream",
                    extra={"user_id": user_id, "key_id": key.id, "reason": reason, "error": str(exc)},
                )

    @classmethod
    async def _delete_upstream(cls, user_id: int, keys: list[str]) -> None:
        """Best-effort removal of credentials our database already retired."""
        live = [key for key in keys if key]
        if not live:
            return
        try:
            client = LitellmKeyClient.from_env()
            await client.delete(live)
        except LitellmError as exc:
            logger.warning(
                "failed to delete superseded credentials upstream",
                extra={"user_id": user_id, "count": len(live), "error": str(exc)},
            )

    @classmethod
    async def revoke(cls, user_id: int) -> dict:
        key = cls._latest_key(user_id)
        if key is None or key.status == KeyStatus.revoked:
            return {"success": True, "revoked": False}

        now = datetime.now()
        with session_make() as session:
            fresh = session.get(Key, key.id)
            if fresh:
                fresh.status = KeyStatus.revoked
                fresh.revoked_at = now
                session.add(fresh)
                session.commit()

        if key.channel == "litellm":
            try:
                client = LitellmKeyClient.from_env()
                await client.delete([key.inner_key or key.value])
            except LitellmError as exc:
                logger.error("failed to delete credential upstream", extra={"user_id": user_id, "error": str(exc)})

        return {"success": True, "revoked": True}

    @classmethod
    def current(cls, user_id: int) -> dict:
        key = cls.live_key_for(user_id)
        return {
            "success": True,
            "credential": cls._payload(key) if key else None,
            "remaining_credits": QuotaService.remaining_credits(user_id),
        }

    @classmethod
    def live_key_for(cls, user_id: int) -> Key | None:
        """Public read for callers that need the newest credential row."""
        return cls._latest_key(user_id)

    @classmethod
    def ttl_hours(cls) -> int:
        return int(round(cls._ttl().total_seconds() / 3600))

    # --- projection ------------------------------------------------------

    @staticmethod
    def _payload(key: Key) -> dict:
        return {
            "key_id": key.id or 0,
            "value": key.value,
            "api_url": env("litellm_url") or "",
            "status": KeyStatus(key.status).name,
            "expires_at": key.expires_at,
            "budget_credits": key.budget_credits or 0,
            "spent_credits": key.spent_credits or 0,
            "remaining_credits": key.remaining_credits(),
            "channel": key.channel or "litellm",
        }
