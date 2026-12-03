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

"""Platform credential endpoints.

Every route is authenticated with `auth_must`, so the user id comes from the
token and never from the request body. A desktop cannot ask for a credential on
behalf of another account, and cannot report usage against one.

Status codes are load-bearing for the desktop:
* 402 — out of credits: switch to BYOK or buy more, do not retry blindly
* 403 — account suspended: stop and show the account state
* 503 — the proxy is unreachable: retry later, do not fall back to a stale key
"""

from fastapi import APIRouter, Depends, HTTPException
from fastapi_babel import _

from app.domains.quota.service.key_service import KeyService
from app.domains.quota.service.quota_service import QuotaService
from app.model.user.key import (
    KeyCredentialOut,
    KeyCurrentOut,
    KeyRevokeOut,
    KeyUsageBatchIn,
    KeyUsageOut,
    QuotaBalanceOut,
)
from app.shared.auth import auth_must
from app.shared.auth.user_auth import V1UserAuth

router = APIRouter(tags=["Quota & Credentials"])

_ERROR_STATUS = {
    "USER_NOT_FOUND": (404, "User not found"),
    "ACCOUNT_BLOCKED": (403, "Account is suspended"),
    "QUOTA_EXHAUSTED": (402, "No credits remaining"),
    "LITELLM_NOT_CONFIGURED": (503, "Model proxy is not configured"),
    "LITELLM_UNAVAILABLE": (503, "Model proxy is unavailable"),
    "KEY_NOT_FOUND": (404, "No credential to renew"),
}


def _raise(result: dict) -> None:
    status, detail = _ERROR_STATUS.get(result.get("error_code", ""), (500, "Credential operation failed"))
    raise HTTPException(status_code=status, detail=_(detail))


@router.post("/key/issue", name="issue platform credential", response_model=KeyCredentialOut)
async def issue_key(auth: V1UserAuth = Depends(auth_must)):
    """Mint a credential, or return the one already live for this account."""
    result = await KeyService.issue(auth.id)
    if not result.get("success"):
        _raise(result)
    return result["credential"]


@router.post("/key/renew", name="renew platform credential", response_model=KeyCredentialOut)
async def renew_key(auth: V1UserAuth = Depends(auth_must)):
    """Re-check balance and status, then extend the credential's clock."""
    result = await KeyService.renew(auth.id)
    if not result.get("success"):
        _raise(result)
    return result["credential"]


@router.get("/key/current", name="current platform credential", response_model=KeyCurrentOut)
async def current_key(auth: V1UserAuth = Depends(auth_must)):
    result = KeyService.current(auth.id)
    return {"credential": result["credential"], "remaining_credits": result["remaining_credits"]}


@router.post("/key/revoke", name="revoke platform credential", response_model=KeyRevokeOut)
async def revoke_key(auth: V1UserAuth = Depends(auth_must)):
    result = await KeyService.revoke(auth.id)
    return {"revoked": bool(result.get("revoked"))}


@router.post("/key/usage", name="report metered usage", response_model=KeyUsageOut)
async def report_usage(payload: KeyUsageBatchIn, auth: V1UserAuth = Depends(auth_must)):
    """Settle reported turns. Credits are computed here, from tokens, not taken
    from the request — a client-side credit number is not evidence of anything."""
    key = KeyService.live_key_for(auth.id)
    return QuotaService.settle(auth.id, payload.reports, key)


@router.get("/quota/balance", name="quota balance", response_model=QuotaBalanceOut)
async def quota_balance(auth: V1UserAuth = Depends(auth_must)):
    return {
        "credits": QuotaService.remaining_credits(auth.id),
        "key_ttl_hours": KeyService.ttl_hours(),
        "credit_per_1k_tokens": QuotaService.credit_rate(),
    }
