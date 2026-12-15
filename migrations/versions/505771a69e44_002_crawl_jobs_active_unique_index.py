"""002_crawl_jobs_active_unique_index

Revision ID: 505771a69e44
Revises: 72959c647381
Create Date: 2026-12-14 17:26:47.931933
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "505771a69e44"
down_revision: Union[str, Sequence[str], None] = "72959c647381"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "uq_crawl_jobs_active_company",
        "crawl_jobs",
        ["company_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )


def downgrade() -> None:
    op.drop_index("uq_crawl_jobs_active_company", table_name="crawl_jobs")
