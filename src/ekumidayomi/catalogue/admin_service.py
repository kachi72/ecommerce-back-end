from dataclasses import dataclass
from uuid import UUID

from ekumidayomi.auth.permissions import Permission, authorize
from ekumidayomi.auth.sessions import Actor
from ekumidayomi.auth.settings import AuthSettings
from ekumidayomi.catalogue import admin_repository as reads
from ekumidayomi.catalogue import schemas as cs
from ekumidayomi.catalogue import service
from ekumidayomi.catalogue.ports import VariantReferenceChecker
from ekumidayomi.db.uow import UnitOfWork


@dataclass(frozen=True, slots=True)
class AdminContext:
    """Bind one request to its durable actor, transaction and configured policies."""

    uow: UnitOfWork
    actor: Actor
    config: AuthSettings
    checker: VariantReferenceChecker
    correlation_id: str


async def _recent(ctx: AdminContext, *, publication: bool = False) -> None:
    """Require a fresh session for the sensitive operation in this transaction."""
    permission = Permission.CATALOGUE_PUBLISH if publication else Permission.CATALOGUE_MANAGE
    await authorize(
        ctx.uow,
        ctx.actor,
        permission,
        recent_seconds=ctx.config.recent_auth_seconds,
        lock=True,
    )


async def list_categories(
    ctx: AdminContext, query: cs.AdminSearch
) -> cs.CataloguePage[cs.AdminRow]:
    """List categories accessible to the catalogue administrator."""
    await authorize(ctx.uow, ctx.actor, Permission.CATALOGUE_MANAGE)
    return await reads.list_rows(ctx.uow, "categories", query)


async def list_collections(
    ctx: AdminContext, query: cs.AdminSearch
) -> cs.CataloguePage[cs.AdminRow]:
    """List collections accessible to the catalogue administrator."""
    await authorize(ctx.uow, ctx.actor, Permission.CATALOGUE_MANAGE)
    return await reads.list_rows(ctx.uow, "collections", query)


async def list_products(
    ctx: AdminContext, query: cs.AdminProductSearch
) -> cs.CataloguePage[cs.AdminRow]:
    """List products accessible to the catalogue administrator."""
    await authorize(ctx.uow, ctx.actor, Permission.CATALOGUE_MANAGE)
    return await reads.list_rows(ctx.uow, "products", query)


async def category_editor(ctx: AdminContext, key: UUID) -> cs.CategoryView:
    """Read a private category editor projection."""
    await authorize(ctx.uow, ctx.actor, Permission.CATALOGUE_MANAGE)
    return await reads.category_editor(ctx.uow, key)


async def collection_editor(ctx: AdminContext, key: UUID) -> cs.CollectionEditor:
    """Read a private collection editor projection."""
    await authorize(ctx.uow, ctx.actor, Permission.CATALOGUE_MANAGE)
    return await reads.collection_editor(ctx.uow, key)


async def product_editor(ctx: AdminContext, key: UUID) -> cs.ProductEditor:
    """Read a private product editor projection."""
    await authorize(ctx.uow, ctx.actor, Permission.CATALOGUE_MANAGE)
    return await reads.product_editor(ctx.uow, key)


async def preview(ctx: AdminContext, key: UUID) -> cs.ProductPreview:
    """Read a private preview projection."""
    await authorize(ctx.uow, ctx.actor, Permission.CATALOGUE_MANAGE)
    return await reads.preview(ctx.uow, key)


async def create_category(
    ctx: AdminContext,
    body: cs.CategoryCreate,
) -> cs.ResourceId:
    """Create category through its transaction-owning command."""
    row = await service.create_category(
        ctx.uow,
        ctx.actor,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def reorder_categories(
    ctx: AdminContext,
    body: cs.CategoryReorder,
) -> None:
    """Reorder categories through its transaction-owning command."""
    await service.reorder_categories(
        ctx.uow,
        ctx.actor,
        body,
        correlation_id=ctx.correlation_id,
    )


async def update_category(
    ctx: AdminContext,
    category_id: UUID,
    body: cs.CategoryUpdate,
) -> cs.ResourceId:
    """Update category through its transaction-owning command."""
    row = await service.update_category(
        ctx.uow,
        ctx.actor,
        category_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def move_category(
    ctx: AdminContext,
    category_id: UUID,
    body: cs.CategoryMove,
) -> cs.ResourceId:
    """Move category through its transaction-owning command."""
    row = await service.move_category(
        ctx.uow,
        ctx.actor,
        category_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def activate_category(
    ctx: AdminContext,
    category_id: UUID,
    body: cs.CategoryActivation,
) -> cs.ResourceId:
    """Activate category through its transaction-owning command."""
    if not body.is_active:
        await _recent(ctx)
    row = await service.set_category_active(
        ctx.uow,
        ctx.actor,
        category_id,
        is_active=body.is_active,
        expected_version=body.expected_version,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def create_collection(
    ctx: AdminContext,
    body: cs.CollectionCreate,
) -> cs.ResourceId:
    """Create collection through its transaction-owning command."""
    row = await service.create_collection(
        ctx.uow,
        ctx.actor,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def reorder_homepage(
    ctx: AdminContext,
    body: cs.HomepageOrder,
) -> None:
    """Reorder homepage through its transaction-owning command."""
    await service.reorder_homepage(
        ctx.uow,
        ctx.actor,
        body.placements,
        correlation_id=ctx.correlation_id,
    )


async def edit_collection(
    ctx: AdminContext,
    collection_id: UUID,
    body: cs.CollectionUpdate,
) -> cs.ResourceId:
    """Edit collection through its transaction-owning command."""
    row = await service.update_collection(
        ctx.uow,
        ctx.actor,
        collection_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def place_collection(
    ctx: AdminContext,
    collection_id: UUID,
    body: cs.HomepagePlacement,
) -> cs.ResourceId:
    """Place collection through its transaction-owning command."""
    row = await service.place_collection(
        ctx.uow,
        ctx.actor,
        collection_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def schedule_collection(
    ctx: AdminContext,
    collection_id: UUID,
    body: cs.CollectionSchedule,
) -> cs.ResourceId:
    """Schedule collection through its transaction-owning command."""
    await _recent(ctx, publication=True)
    row = await service.schedule_collection(
        ctx.uow,
        ctx.actor,
        collection_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def publish_collection(
    ctx: AdminContext,
    collection_id: UUID,
    body: cs.ObservedVersion,
) -> cs.PublishedResource:
    """Publish collection through its transaction-owning command."""
    await _recent(ctx, publication=True)
    row = await service.publish_collection(
        ctx.uow,
        ctx.actor,
        collection_id,
        body.expected_version,
        correlation_id=ctx.correlation_id,
    )
    return cs.PublishedResource(id=row.id, version=row.version, missing=())


async def unpublish_collection(
    ctx: AdminContext,
    collection_id: UUID,
    body: cs.ObservedVersion,
) -> cs.ResourceId:
    """Unpublish collection through its transaction-owning command."""
    await _recent(ctx, publication=True)
    row = await service.unpublish_collection(
        ctx.uow,
        ctx.actor,
        collection_id,
        body.expected_version,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def archive_collection(
    ctx: AdminContext,
    collection_id: UUID,
    body: cs.ObservedVersion,
) -> cs.ResourceId:
    """Archive collection through its transaction-owning command."""
    await _recent(ctx)
    row = await service.archive_collection(
        ctx.uow,
        ctx.actor,
        collection_id,
        body.expected_version,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def add_member(
    ctx: AdminContext,
    collection_id: UUID,
    body: cs.CollectionMembershipInput,
) -> cs.ResourceId:
    """Add member through its transaction-owning command."""
    row = await service.add_collection_product(
        ctx.uow,
        ctx.actor,
        collection_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def reorder_members(
    ctx: AdminContext,
    collection_id: UUID,
    body: cs.CollectionReorder,
) -> cs.ResourceId:
    """Reorder members through its transaction-owning command."""
    row = await service.reorder_collection_products(
        ctx.uow,
        ctx.actor,
        collection_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def schedule_member(
    ctx: AdminContext,
    collection_id: UUID,
    member_id: UUID,
    body: cs.CollectionSchedule,
) -> cs.ResourceId:
    """Schedule member through its transaction-owning command."""
    row = await service.schedule_collection_member(
        ctx.uow,
        ctx.actor,
        collection_id,
        member_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def remove_member(
    ctx: AdminContext,
    collection_id: UUID,
    member_id: UUID,
    body: cs.ObservedVersion,
) -> None:
    """Remove member through its transaction-owning command."""
    await _recent(ctx)
    await service.remove_collection_product(
        ctx.uow,
        ctx.actor,
        collection_id,
        member_id,
        body.expected_version,
        correlation_id=ctx.correlation_id,
    )


async def create_product(
    ctx: AdminContext,
    body: cs.ProductCreate,
) -> cs.ResourceId:
    """Create product through its transaction-owning command."""
    row = await service.create_product(
        ctx.uow,
        ctx.actor,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def edit_product(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.ProductEdit,
) -> cs.ResourceId:
    """Edit product through its transaction-owning command."""
    row = await service.edit_product(
        ctx.uow,
        ctx.actor,
        product_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def change_product_slug(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.SlugChange,
) -> cs.ResourceId:
    """Change product slug through its transaction-owning command."""
    row = await service.change_product_slug(
        ctx.uow,
        ctx.actor,
        product_id,
        body.expected_version,
        body.slug,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def categorize_product(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.CategoryAssignment,
) -> cs.ResourceId:
    """Categorize product through its transaction-owning command."""
    row = await service.categorize_product(
        ctx.uow,
        ctx.actor,
        product_id,
        body.expected_version,
        body.categories,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def tag_product(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.TagAssignment,
) -> cs.ResourceId:
    """Tag product through its transaction-owning command."""
    row = await service.tag_product(
        ctx.uow,
        ctx.actor,
        product_id,
        body.expected_version,
        body.tags,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def schedule_product(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.ProductSchedule,
) -> cs.ResourceId:
    """Schedule product through its transaction-owning command."""
    await _recent(ctx, publication=True)
    row = await service.schedule_product(
        ctx.uow,
        ctx.actor,
        product_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def publish_product(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.ObservedVersion,
) -> cs.PublishedResource:
    """Publish product through its transaction-owning command."""
    await _recent(ctx, publication=True)
    row = await service.publish_product(
        ctx.uow,
        ctx.actor,
        product_id,
        body.expected_version,
        correlation_id=ctx.correlation_id,
    )
    return cs.PublishedResource(id=row.id, version=row.version, missing=())


async def unpublish_product(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.ObservedVersion,
) -> cs.ResourceId:
    """Unpublish product through its transaction-owning command."""
    await _recent(ctx, publication=True)
    row = await service.unpublish_product(
        ctx.uow,
        ctx.actor,
        product_id,
        body.expected_version,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def archive_product(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.ObservedVersion,
) -> cs.ResourceId:
    """Archive product through its transaction-owning command."""
    await _recent(ctx)
    row = await service.archive_product(
        ctx.uow,
        ctx.actor,
        product_id,
        body.expected_version,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def duplicate_product(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.DuplicateProduct,
) -> cs.ResourceId:
    """Duplicate product through its transaction-owning command."""
    row = await service.duplicate_product(
        ctx.uow,
        ctx.actor,
        product_id,
        body,
        recent_seconds=ctx.config.recent_auth_seconds,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def create_option(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.OptionWrite,
) -> cs.ResourceId:
    """Create option through its transaction-owning command."""
    row = await service.save_option(
        ctx.uow,
        ctx.actor,
        product_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def reorder_options(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.CatalogueOrder,
) -> None:
    """Reorder options through its transaction-owning command."""
    await service.reorder_options(
        ctx.uow,
        ctx.actor,
        product_id,
        body,
        correlation_id=ctx.correlation_id,
    )


async def edit_option(
    ctx: AdminContext,
    product_id: UUID,
    option_id: UUID,
    body: cs.OptionWrite,
) -> cs.ResourceId:
    """Edit option through its transaction-owning command."""
    row = await service.save_option(
        ctx.uow,
        ctx.actor,
        product_id,
        body,
        option_id=option_id,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def create_value(
    ctx: AdminContext,
    product_id: UUID,
    option_id: UUID,
    body: cs.OptionValueWrite,
) -> cs.ResourceId:
    """Create value through its transaction-owning command."""
    row = await service.save_option_value(
        ctx.uow,
        ctx.actor,
        product_id,
        option_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def reorder_values(
    ctx: AdminContext,
    product_id: UUID,
    option_id: UUID,
    body: cs.CatalogueOrder,
) -> None:
    """Reorder values through its transaction-owning command."""
    await service.reorder_options(
        ctx.uow,
        ctx.actor,
        product_id,
        body,
        option_id=option_id,
        correlation_id=ctx.correlation_id,
    )


async def edit_value(
    ctx: AdminContext,
    product_id: UUID,
    option_id: UUID,
    value_id: UUID,
    body: cs.OptionValueWrite,
) -> cs.ResourceId:
    """Edit value through its transaction-owning command."""
    row = await service.save_option_value(
        ctx.uow,
        ctx.actor,
        product_id,
        option_id,
        body,
        value_id=value_id,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def create_variant(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.VariantCreate,
) -> cs.ResourceId:
    """Create variant through its transaction-owning command."""
    row = await service.create_variant(
        ctx.uow,
        ctx.actor,
        product_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def reorder_variants(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.CatalogueOrder,
) -> None:
    """Reorder variants through its transaction-owning command."""
    await service.reorder_variants(
        ctx.uow,
        ctx.actor,
        product_id,
        body,
        correlation_id=ctx.correlation_id,
    )


async def generate_matrix(
    ctx: AdminContext,
    product_id: UUID,
    body: cs.VariantMatrixInput,
) -> tuple[cs.ResourceId, ...]:
    """Generate matrix through its transaction-owning command."""
    rows = await service.generate_variant_matrix(
        ctx.uow,
        ctx.actor,
        product_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return tuple(cs.ResourceId(id=row.id) for row in rows)


async def rename_variant(
    ctx: AdminContext,
    product_id: UUID,
    variant_id: UUID,
    body: cs.VariantRename,
) -> cs.ResourceId:
    """Rename variant through its transaction-owning command."""
    row = await service.rename_variant(
        ctx.uow,
        ctx.actor,
        product_id,
        variant_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def activate_variant(
    ctx: AdminContext,
    product_id: UUID,
    variant_id: UUID,
    body: cs.VariantActivation,
) -> cs.ResourceId:
    """Activate variant through its transaction-owning command."""
    if not body.is_active:
        await _recent(ctx)
    row = await service.set_variant_active(
        ctx.uow,
        ctx.actor,
        product_id,
        variant_id,
        body,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)


async def change_sku(
    ctx: AdminContext,
    product_id: UUID,
    variant_id: UUID,
    body: cs.VariantSkuChange,
) -> cs.ResourceId:
    """Change sku through its transaction-owning command."""
    await _recent(ctx)
    row = await service.change_variant_sku(
        ctx.uow,
        ctx.actor,
        product_id,
        variant_id,
        body,
        checker=ctx.checker,
        correlation_id=ctx.correlation_id,
    )
    return cs.ResourceId(id=row.id)
