"""Let a call analysis refuse to give a score, and say why.

До этой ревизии оценка ставилась всегда. Даже когда голоса не были
разделены и неизвестно, кто из говорящих администратор, в колонке score
оказывалось число — посчитанное по критериям, но приписанное неизвестно
кому. Такие строки попадали в средние по сотрудникам наравне с
достоверными.

Теперь score = NULL означает отказ оценивать. Причина лежит в
score_reason, а roles_resolved позволяет отфильтровать такие разборы в
отчётности, не выводя это из NULL косвенно.

Уже сохранённые строки помечаются engine_version = 'v1' и
roles_resolved = NULL: пересчитать их задним числом нельзя — расшифровок
мы не храним намеренно, — а выдавать их за проверенные нельзя тем более.

Revision ID: 20260921_0041
Revises: 20260911_0040
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260921_0041"
down_revision: str | None = "20260911_0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "call_quality_analyses",
        sa.Column("score_reason", sa.Text(), nullable=True),
    )
    op.add_column(
        "call_quality_analyses",
        sa.Column("roles_resolved", sa.Boolean(), nullable=True),
    )
    op.add_column(
        "call_quality_analyses",
        sa.Column("engine_version", sa.String(length=20), nullable=True),
    )
    op.create_index(
        "ix_call_quality_analyses_roles_resolved",
        "call_quality_analyses",
        ["roles_resolved"],
    )
    op.create_index(
        "ix_call_quality_analyses_engine_version",
        "call_quality_analyses",
        ["engine_version"],
    )
    # Существующие разборы помечаются прежней версией. roles_resolved
    # остаётся NULL — это «неизвестно», а не «нет»: часть тех разборов
    # роли определила верно, но отличить их уже нечем.
    op.execute(
        "UPDATE call_quality_analyses SET engine_version = 'v1' "
        "WHERE engine_version IS NULL"
    )


def downgrade() -> None:
    op.drop_index(
        "ix_call_quality_analyses_engine_version",
        table_name="call_quality_analyses",
    )
    op.drop_index(
        "ix_call_quality_analyses_roles_resolved",
        table_name="call_quality_analyses",
    )
    op.drop_column("call_quality_analyses", "engine_version")
    op.drop_column("call_quality_analyses", "roles_resolved")
    op.drop_column("call_quality_analyses", "score_reason")
