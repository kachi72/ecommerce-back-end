"""Exercise the real catalogue DDL without metadata.create_all."""

from uuid import uuid4

import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.dialects.postgresql import ENUM
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from ekumidayomi.core.settings import Settings
from ekumidayomi.db.base import Base
from ekumidayomi.tests.unit.db.test_migrations import get_script_directory


def catalogue_inventory(connection: sa.Connection) -> dict[str, set[str | None]]:
    """Capture catalogue table and index names at a real revision boundary."""
    inspector = sa.inspect(connection)
    return {
        table: {index["name"] for index in inspector.get_indexes(table)}
        for table in inspector.get_table_names()
        if table.startswith("catalogue_")
    }


def verify_head(connection: sa.Connection) -> None:
    """Check model parity, CHECK names, partial uniqueness and the migration seed."""
    ctx = MigrationContext.configure(
        connection, opts={"compare_type": True, "compare_server_default": True}
    )
    assert compare_metadata(ctx, Base.metadata) == []
    inspector = sa.inspect(connection)
    for table in Base.metadata.sorted_tables:
        if not table.name.startswith("catalogue_"):
            continue
        checks = {
            str(item.name) for item in table.constraints if isinstance(item, sa.CheckConstraint)
        }
        assert {item["name"] for item in inspector.get_check_constraints(table.name)} == checks
        assert not any(isinstance(col["type"], ENUM) for col in inspector.get_columns(table.name))
    indexes = inspector.get_indexes("catalogue_product_categories")
    assert any(
        index["unique"]
        and index["column_names"] == ["product_id"]
        and "is_primary" in str(index.get("dialect_options", {}).get("postgresql_where", ""))
        for index in indexes
    )
    state = Base.metadata.tables["catalogue_cache_state"]
    seed = connection.execute(
        sa.select(
            state.c.id,
            state.c.taxonomy_generation,
            state.c.collection_generation,
            state.c.product_generation,
        )
    ).one()
    assert tuple(seed) == (1, 1, 1, 1)


def round_trip(connection: sa.Connection) -> None:
    """Revisit every catalogue revision boundary and compare the rebuilt head."""
    scripts = get_script_directory()
    before = "6f324ef7deca"
    foundation = list(reversed(list(scripts.iterate_revisions(before, "base"))))
    catalogue = list(reversed(list(scripts.iterate_revisions("015", before))))
    assert [r.revision for r in catalogue] == [
        "60237eda9373",
        "f78445e50354",
        "012",
        "013",
        "014",
        "015",
    ]
    assert sa.inspect(connection).get_table_names() == []
    with Operations.context(MigrationContext.configure(connection)):
        for revision in foundation:
            revision.module.upgrade()
        previous = []
        for revision in catalogue:
            previous.append(catalogue_inventory(connection))
            revision.module.upgrade()
        verify_head(connection)
        for revision, expected in zip(reversed(catalogue), reversed(previous), strict=True):
            revision.module.downgrade()
            assert catalogue_inventory(connection) == expected
        for revision in catalogue:
            revision.module.upgrade()
        verify_head(connection)


async def test_catalogue_revision_round_trip(test_settings: Settings) -> None:
    """Run in a transactionally disposable schema with no public-table fallback."""
    schema = f"catalogue_gate_{uuid4().hex}"
    owner = create_async_engine(test_settings.test_database_url, poolclass=NullPool)
    scoped = create_async_engine(
        test_settings.test_database_url,
        poolclass=NullPool,
        connect_args={"server_settings": {"search_path": schema}},
    )
    try:
        async with owner.begin() as conn:
            await conn.execute(sa.schema.CreateSchema(schema))
        try:
            async with scoped.connect() as conn:
                assert await conn.scalar(sa.text("select current_schema()")) == schema
                await conn.run_sync(round_trip)
        finally:
            async with owner.begin() as conn:
                await conn.execute(sa.schema.DropSchema(schema, cascade=True))
    finally:
        await scoped.dispose()
        await owner.dispose()
