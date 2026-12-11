"""Create weather measurements table."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "b39a20261208"
down_revision = "8f2ab6c912de"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "weather_measurements",

        sa.Column(
            "event_id",
            sa.String(64),
            primary_key=True
        ),

        sa.Column(
            "observation_date",
            sa.Date(),
            nullable=False
        ),

        sa.Column(
            "ingested_at_utc",
            sa.DateTime(timezone=True),
            nullable=False
        ),

        sa.Column("source", sa.String(150), nullable=False),
        sa.Column("model", sa.String(50), nullable=False),

        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),

        sa.Column("timezone", sa.String(100), nullable=False),

        sa.Column(
            "collection_mode",
            sa.String(50),
            nullable=False
        ),

        sa.Column(
            "data_type",
            sa.String(200),
            nullable=False
        ),

        sa.Column(
            "measurements",
            postgresql.JSONB(),
            nullable=False
        ),

        sa.Column(
            "units",
            postgresql.JSONB(),
            nullable=False
        ),

        sa.Column(
            "missing_variables",
            postgresql.JSONB(),
            nullable=False
        ),

        sa.Column(
            "climatic_deficit_mm",
            sa.Float(),
            nullable=False
        ),

        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False
        )
    )

    op.create_index(
        "ix_weather_observation_date",
        "weather_measurements",
        ["observation_date"]
    )


def downgrade():
    op.drop_index(
        "ix_weather_observation_date",
        table_name="weather_measurements"
    )

    op.drop_table("weather_measurements")
