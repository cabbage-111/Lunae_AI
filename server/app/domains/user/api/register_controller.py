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

"""v1 Registration - creates a real per-user account.

This is the identity source that makes data isolation possible: every desktop
or web client must obtain its own user id here instead of sharing the single
local admin account handed out by ``/user/auto-login``.
"""

import re
import uuid

from fastapi import APIRouter, Depends
from fastapi_babel import _
from loguru import logger
from sqlmodel import Session

from app.core import code
from app.core.database import session
from app.model.user.user import LoginResponse, RegisterIn, Status, User
from app.shared.auth import create_access_token, create_refresh_token
from app.shared.exception import UserException

router = APIRouter(tags=["V1 Register"])

_USERNAME_MAX = 128
_USERNAME_BASE_MAX = 32
_USERNAME_SUFFIX_ATTEMPTS = 1000


def _username_base(email: str) -> str:
    local_part = email.split("@", 1)[0].lower()
    cleaned = re.sub(r"[^a-z0-9_]", "", local_part)
    return (cleaned or "user")[:_USERNAME_BASE_MAX]


def _unique_username(email: str, db_session: Session) -> str:
    base = _username_base(email)
    candidate = base
    for _attempt in range(_USERNAME_SUFFIX_ATTEMPTS):
        taken = User.by(User.username == candidate, s=db_session).one_or_none()
        if taken is None:
            return candidate
        candidate = f"{base}_{_attempt + 1}"
    # Fall back to a random suffix that cannot realistically collide.
    return f"{base}_{uuid.uuid4().hex[:8]}"[:_USERNAME_MAX]


@router.post("/register", name="register user", response_model=LoginResponse)
def register(data: RegisterIn, db_session: Session = Depends(session)) -> LoginResponse:
    """Create an account and return the tokens so the client can start using it.

    ``RegisterIn`` already validates password strength and hashes the value in
    its ``field_validator``, so ``data.password`` is a digest at this point.
    """
    existing = User.by(User.email == data.email, s=db_session).one_or_none()
    if existing is not None:
        raise UserException(code.error, _("This email is already registered"))

    if data.invite_code:
        # No invite table exists yet; keep the value visible in logs so the
        # field is not silently dropped once invite gating is implemented.
        logger.info(
            "Register with invite code",
            extra={"email": data.email, "invite_code": data.invite_code},
        )

    username = _unique_username(data.email, db_session)

    with db_session as s:
        try:
            user = User(
                email=data.email,
                username=username,
                password=data.password,
                nickname=username,
                status=Status.Normal.value,
            )
            s.add(user)
            s.commit()
            s.refresh(user)
        except Exception as exc:
            s.rollback()
            logger.error(
                "Failed to create user",
                extra={"email": data.email, "error": str(exc)},
                exc_info=True,
            )
            raise UserException(code.error, _("Failed to create user")) from exc

    logger.info(
        "User registered",
        extra={"user_id": user.id, "email": user.email},
    )

    return LoginResponse(
        token=create_access_token(user.id),
        email=user.email,
        user_id=user.id,
        refresh_token=create_refresh_token(user.id),
    )
