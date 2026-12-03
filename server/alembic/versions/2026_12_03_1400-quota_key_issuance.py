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

"""Give a platform-issued key an enforceable lifecycle.

Revision ID: quota_key_issuance
Revises: mcp_user_headers

The `key` table could store a credential but not govern it: no expiry, no
budget, no usage. That made every existing row a plaintext credential with an
unlimited lifetime, and made "top up / expire / suspend" impossible to express.

Six columns are added rather than a side table, because they are read on every
renew and a join would only exist to avoid nullable columns:

* expires_at        — the 24h clock the desktop must refresh against
* budget_credits    — ceiling granted for the current period
* spent_credits     — what the desktop has reported for that period
* period_started_at — when the current period's budget was granted
* last_renewed_at   — last successful renewal
* revoked_at        — non-null means unusable regardless of expiry

`key_usage_report` is new and carries the client idempotency key, because
`user_credits_record.source_id` is an Integer and cannot hold a client UUID
without collisions.

Existing rows keep working: NULL expires_at is treated as "issued before this
column existed" and is rejected by `Key.is_live`, which is the correct outcome
for a credential that was never metered. Operators re-issue instead of
backfilling invented expiry dates.
"""

import sqlalchemy as sa

from alembic import op

revision = "quota_key_issuance"
down_revision = "mcp_user_headers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("key", sa.Column("expires_at", sa.DateTime(), nullable=True))
    op.add_column(
        "key",
        sa.Column("budget_credits", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "key",
        sa.Column("spent_credits", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column("key", sa.Column("period_started_at", sa.DateTime(), nullable=True))
    op.add_column("key", sa.Column("last_renewed_at", sa.DateTime(), nullable=True))
    op.add_column("key", sa.Column("revoked_at", sa.DateTime(), nullable=True))
    op.add_column(
        "key",
        sa.Column("channel", sa.String(length=32), server_default="litellm", nullable=False),
    )
    op.create_index(op.f("ix_key_expires_at"), "key", ["expires_at"], unique=False)

    op.create_table(
        "key_usage_report",
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.Column("updated_at", sa.TIMESTAMP(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("key_id", sa.Integer(), server_default="0", nullable=False),
        sa.Column("report_id", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completion_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("credits", sa.Integer(), server_default="0", nullable=False),
        sa.Column("task_id", sa.String(length=128), nullable=False),
        sa.Column("remark", sa.String(length=255), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "report_id", name="uq_key_usage_report_user_report"),
    )
    op.create_index(op.f("ix_key_usage_report_user_id"), "key_usage_report", ["user_id"], unique=False)
    op.create_index(op.f("ix_key_usage_report_key_id"), "key_usage_report", ["key_id"], unique=False)
    op.create_index(op.f("ix_key_usage_report_report_id"), "key_usage_report", ["report_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_key_usage_report_report_id"), table_name="key_usage_report")
    op.drop_index(op.f("ix_key_usage_report_key_id"), table_name="key_usage_report")
    op.drop_index(op.f("ix_key_usage_report_user_id"), table_name="key_usage_report")
    op.drop_table("key_usage_report")

    op.drop_index(op.f("ix_key_expires_at"), table_name="key")
    op.drop_column("key", "channel")
    op.drop_column("key", "revoked_at")
    op.drop_column("key", "last_renewed_at")
    op.drop_column("key", "period_started_at")
    op.drop_column("key", "spent_credits")
    op.drop_column("key", "budget_credits")
    op.drop_column("key", "expires_at")
