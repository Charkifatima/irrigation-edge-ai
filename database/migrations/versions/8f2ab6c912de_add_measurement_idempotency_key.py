"""Add a database-enforced measurement idempotency key.

Revision ID: 8f2ab6c912de
Revises: ec7b933177c6
Create Date: 2026-12-07
"""

from typing import Sequence, Union

from alembic import op


revision: str = "8f2ab6c912de"
down_revision: Union[str, Sequence[str], None] = "ec7b933177c6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_measurements_sensor_sequence_timestamp",
        "measurements",
        ["sensor_id", "sequence", "timestamp_utc"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_measurements_sensor_sequence_timestamp",
        "measurements",
        type_="unique",
    )
