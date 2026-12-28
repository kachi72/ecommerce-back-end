"""Add the singleton catalogue cache generations."""

import sqlalchemy as sa
from alembic import op

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create and seed the version counters before enabling generation-aware writers."""
    state = op.create_table(
        "catalogue_cache_state",
        sa.Column("id", sa.SmallInteger(), nullable=False, autoincrement=False),
        sa.Column("taxonomy_generation", sa.BigInteger(), server_default="1", nullable=False),
        sa.Column("collection_generation", sa.BigInteger(), server_default="1", nullable=False),
        sa.Column("product_generation", sa.BigInteger(), server_default="1", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_catalogue_cache_state")),
        sa.CheckConstraint("id = 1", name=op.f("ck_catalogue_cache_state_singleton_id")),
        sa.CheckConstraint(
            "taxonomy_generation >= 1",
            name=op.f("ck_catalogue_cache_state_taxonomy_generation_positive"),
        ),
        sa.CheckConstraint(
            "collection_generation >= 1",
            name=op.f("ck_catalogue_cache_state_collection_generation_positive"),
        ),
        sa.CheckConstraint(
            "product_generation >= 1",
            name=op.f("ck_catalogue_cache_state_product_generation_positive"),
        ),
    )
    op.bulk_insert(state, [{"id": 1}])


def downgrade() -> None:
    """Remove the generation state after reverting the application."""
    op.drop_table("catalogue_cache_state")
