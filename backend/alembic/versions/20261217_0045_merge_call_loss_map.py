"""Merge production analytics and call-loss migration branches.

Revision ID: 20261217_0045
Revises: 20261211_0044, 20261214_0044
"""

from collections.abc import Sequence


revision: str = "20261217_0045"
down_revision: tuple[str, str] = ("20261211_0044", "20261214_0044")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Join the two additive migration branches without changing data."""


def downgrade() -> None:
    """Splitting the history requires no schema change."""
