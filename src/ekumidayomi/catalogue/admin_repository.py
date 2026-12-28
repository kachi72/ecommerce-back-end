from typing import Literal
from uuid import UUID

import sqlalchemy as sa

from ekumidayomi.catalogue import errors
from ekumidayomi.catalogue import repository as repo
from ekumidayomi.catalogue import schemas as cs
from ekumidayomi.catalogue.model import Category, Collection, Product, ProductVariant
from ekumidayomi.db.uow import UnitOfWork


async def list_rows(
    uow: UnitOfWork,
    kind: Literal["categories", "collections", "products"],
    query: cs.AdminSearch,
) -> cs.CataloguePage[cs.AdminRow]:
    """Return a stable private page across all publication states."""
    if kind == "products":
        stmt = sa.select(
            Product.id,
            Product.name.label("name"),
            Product.slug,
            Product.version,
            Product.status.label("state"),
        )
        if isinstance(query, cs.AdminProductSearch) and query.sku is not None:
            stmt = stmt.where(
                sa.exists().where(
                    ProductVariant.product_id == Product.id,
                    ProductVariant.sku == query.sku,
                )
            )
    elif kind == "collections":
        stmt = sa.select(
            Collection.id,
            Collection.title.label("name"),
            Collection.slug,
            Collection.version,
            Collection.status.label("state"),
        )
    else:
        state = sa.case((Category.is_active, "active"), else_="inactive").label("state")
        stmt = sa.select(
            Category.id, Category.name.label("name"), Category.slug, Category.version, state
        )
    rows = stmt.subquery()
    filtered = sa.select(rows)
    if query.id is not None:
        filtered = filtered.where(rows.c.id == query.id)
    if query.slug is not None:
        filtered = filtered.where(rows.c.slug == query.slug)
    total = await uow.session.scalar(sa.select(sa.func.count()).select_from(filtered.subquery()))
    result = await uow.session.execute(
        filtered.order_by(rows.c.name, rows.c.id)
        .offset((query.page - 1) * query.page_size)
        .limit(query.page_size)
    )
    return cs.CataloguePage[cs.AdminRow](
        items=tuple(cs.AdminRow.model_validate(row) for row in result.mappings()),
        total=total or 0,
        page=query.page,
        page_size=query.page_size,
    )


async def product_editor(uow: UnitOfWork, key: UUID) -> cs.ProductEditor:
    """Load one product with private configuration and edit versions."""
    row = await repo.find_product(uow, key)
    if row is None:
        raise errors.ProductNotFoundError()
    return cs.ProductEditor(
        product=await repo.product_admin_view(uow, row),
        options=await repo.option_views(uow, key),
        variants=await repo.variant_views(uow, key),
    )


async def collection_editor(uow: UnitOfWork, key: UUID) -> cs.CollectionEditor:
    """Load the collection and its ordered members, including hidden members."""
    row = await repo.find_collection(uow, key)
    if row is None:
        raise errors.CollectionNotFoundError()
    return cs.CollectionEditor(
        **cs.CollectionSummary.model_validate(row).model_dump(),
        description=row.description,
        status=row.status,
        version=row.version,
        publish_starts_at=row.publish_starts_at,
        publish_ends_at=row.publish_ends_at,
        members=tuple(
            cs.AdminMember.model_validate(member, from_attributes=True)
            for member in await repo.collection_members(uow, key)
        ),
    )


async def category_editor(uow: UnitOfWork, key: UUID) -> cs.CategoryView:
    """Return an individual category and its current placement."""
    row = await repo.find_category(uow, key)
    if row is None:
        raise errors.CategoryNotFoundError()
    return cs.CategoryView.model_validate(row, from_attributes=True)


async def preview(uow: UnitOfWork, key: UUID) -> cs.ProductPreview:
    """Project private content into the storefront shape without public visibility filtering."""
    editor = await product_editor(uow, key)
    row = editor.product
    active = tuple(
        cs.VariantView(id=v.id, name=v.name, selections=v.selections)
        for v in editor.variants
        if v.is_active and len(v.selections) == len(editor.options)
    )
    used = {selection.value_id for v in active for selection in v.selections}
    options = tuple(
        o.model_copy(update={"values": tuple(v for v in o.values if v.id in used)})
        for o in editor.options
    )
    detail = cs.ProductDetail(
        id=row.id,
        slug=row.slug,
        name=row.name,
        short_description=row.short_description,
        description=row.description,
        material=row.material,
        care_instructions=row.care_instructions,
        fit_notes=row.fit_notes,
        options=options,
        variants=active,
    )
    return cs.ProductPreview(
        product=detail,
        status=row.status,
        version=row.version,
        publish_starts_at=row.publish_starts_at,
        publish_ends_at=row.publish_ends_at,
    )
