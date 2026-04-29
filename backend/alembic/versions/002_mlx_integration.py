"""Multilogin X integration: add profile_id and job_type to jobs

Revision ID: 002_mlx_integration
Revises: 001_initial
Create Date: 2026-04-16
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "002_mlx_integration"
down_revision: Union[str, None] = "001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Create the jobtype enum (Postgres-level)
    job_type_enum = sa.Enum(
        "warmup",
        "review",
        "keep_alive",
        "cleanup",
        name="jobtype",
    )
    job_type_enum.create(op.get_bind(), checkfirst=True)

    op.add_column(
        "jobs",
        sa.Column("profile_id", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "jobs",
        sa.Column(
            "job_type",
            job_type_enum,
            nullable=False,
            server_default="review",
        ),
    )


def downgrade() -> None:
    op.drop_column("jobs", "job_type")
    op.drop_column("jobs", "profile_id")
    sa.Enum(name="jobtype").drop(op.get_bind(), checkfirst=True)
