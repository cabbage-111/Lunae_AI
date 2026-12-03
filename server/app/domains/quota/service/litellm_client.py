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

"""Minimal LiteLLM proxy admin client — virtual key issuance only.

Three rules from the product contract are enforced here rather than in callers:

1. Only virtual keys leave this module. The upstream provider key never does,
   and there is no code path that reads it.
2. `max_budget` is optional and expressed in USD because that is what LiteLLM
   understands. Callers convert credits -> USD so a unit mismatch cannot leak
   into the client.
3. Every failure raises. A silent `None` here would mean "issued a key that
   cannot be revoked", which is worse than failing the request.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import httpx

from app.core.environment import env
from app.shared.http import trace_httpx_client

logger = logging.getLogger("litellm_client")

GENERATE_PATH = "/key/generate"
UPDATE_PATH = "/key/update"
INFO_PATH = "/key/info"
DELETE_PATH = "/key/delete"
REGENERATE_PATH = "/key/regenerate"


class LitellmError(RuntimeError):
    """A LiteLLM admin call failed. Message is safe to log, not to return."""

    def __init__(self, message: str, *, status: int | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body[:500]


class LitellmNotConfigured(LitellmError):
    """No `litellm_url` in the environment — there is no proxy to issue against."""


class LitellmKeyClient:
    def __init__(self, base_url: str, master_key: str = "", timeout: float = 10.0):
        self._base = base_url.rstrip("/")
        self._master_key = master_key
        self._timeout = timeout

    @classmethod
    def from_env(cls) -> "LitellmKeyClient":
        base = env("litellm_url")
        if not base:
            raise LitellmNotConfigured("litellm_url is not configured")
        timeout_raw = env("litellm_admin_timeout", "10")
        try:
            timeout = float(timeout_raw)
        except (TypeError, ValueError):
            timeout = 10.0
        return cls(base, env("litellm_master_key", "") or "", timeout)

    @property
    def base_url(self) -> str:
        return self._base

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._master_key:
            headers["Authorization"] = f"Bearer {self._master_key}"
        return headers

    def _url(self, path: str) -> str:
        return f"{self._base}{path}"

    @staticmethod
    def _raise_for(response: httpx.Response, action: str) -> dict[str, Any]:
        if response.status_code >= 400:
            body = ""
            try:
                body = response.text
            except Exception:  # pragma: no cover - defensive
                body = ""
            logger.error(
                "LiteLLM admin call failed",
                extra={"action": action, "status": response.status_code, "body": body[:500]},
            )
            raise LitellmError(
                f"litellm {action} failed with {response.status_code}",
                status=response.status_code,
                body=body,
            )
        if not response.content:
            return {}
        try:
            payload = response.json()
        except ValueError:
            return {}
        return payload if isinstance(payload, dict) else {}

    async def generate(
        self,
        *,
        user_id: int,
        alias: str,
        expires_at: datetime,
        max_budget: float | None = None,
        models: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Mint a virtual key.

        Returns `{"key": "sk-...", "token": "<identity>"}`. `token` is the
        LiteLLM-side identity used for later admin calls; it is stored in
        `Key.inner_key` so the client value can be rotated without losing the
        ability to revoke it.
        """
        payload: dict[str, Any] = {
            "key_alias": alias,
            "user_id": str(user_id),
            "expires": expires_at.isoformat(),
            "metadata": {"app_user_id": str(user_id), **(metadata or {})},
        }
        if max_budget is not None and max_budget > 0:
            payload["max_budget"] = round(float(max_budget), 6)
            payload["budget_duration"] = "24h"
        if models:
            payload["models"] = models

        async with trace_httpx_client(timeout=self._timeout) as client:
            response = await client.post(
                self._url(GENERATE_PATH), json=payload, headers=self._headers()
            )
        data = self._raise_for(response, "key/generate")

        key_value = data.get("key") or data.get("token")
        if not key_value:
            raise LitellmError("litellm key/generate returned no key", body=str(data))
        return {
            "key": str(key_value),
            "token": str(data.get("token") or key_value),
            "raw": data,
        }

    async def update(
        self,
        *,
        key: str,
        expires_at: datetime | None = None,
        max_budget: float | None = None,
        blocked: bool | None = None,
    ) -> dict[str, Any]:
        """Extend expiry, move the ceiling, or block. Omitted fields are untouched."""
        payload: dict[str, Any] = {"key": key}
        if expires_at is not None:
            payload["expires"] = expires_at.isoformat()
        if max_budget is not None and max_budget > 0:
            payload["max_budget"] = round(float(max_budget), 6)
        if blocked is not None:
            payload["blocked"] = bool(blocked)

        async with trace_httpx_client(timeout=self._timeout) as client:
            response = await client.post(
                self._url(UPDATE_PATH), json=payload, headers=self._headers()
            )
        return self._raise_for(response, "key/update")

    async def info(self, key: str) -> dict[str, Any] | None:
        """Return the key record, or None when LiteLLM does not know it."""
        async with trace_httpx_client(timeout=self._timeout) as client:
            response = await client.get(
                self._url(INFO_PATH), params={"key": key}, headers=self._headers()
            )
        if response.status_code == 404:
            return None
        data = self._raise_for(response, "key/info")
        return data.get("info") or data or None

    async def delete(self, keys: list[str]) -> dict[str, Any]:
        if not keys:
            return {}
        async with trace_httpx_client(timeout=self._timeout) as client:
            response = await client.post(
                self._url(DELETE_PATH), json={"keys": keys}, headers=self._headers()
            )
        return self._raise_for(response, "key/delete")
