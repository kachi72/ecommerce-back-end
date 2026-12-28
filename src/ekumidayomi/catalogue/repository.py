"""Explicit adjacency-list queries. Writers serialize structural checks in PostgreSQL."""

from collections import defaultdict
from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import InstrumentedAttribute, aliased
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import CTE

from ekumidayomi.audit.model import AuditRecord
from ekumidayomi.catalogue import schemas as product_schemas
from ekumidayomi.catalogue.errors import ProductNotFoundError
from ekumidayomi.catalogue.model import (
    Category,
    Collection,
    CollectionProduct,
    Product,
    ProductCategory,
    ProductOption,
    ProductOptionValue,
    ProductSlugAlias,
    ProductTag,
    ProductVariant,
    Tag,
    VariantOptionValue,
)
from ekumidayomi.catalogue.query import CatalogueQuery
from ekumidayomi.catalogue.search import search_vector
from ekumidayomi.catalogue.types import CollectionStatus, ProductStatus
from ekumidayomi.core.types import require_utc
from ekumidayomi.db.uow import UnitOfWork

CATEGORY_TREE_LOCK = 3_001_001


async def lock_category_tree(uow: UnitOfWork) -> None:
    """Acquire the shared tree-writer advisory lock until this transaction ends."""
    await uow.session.execute(sa.select(sa.func.pg_advisory_xact_lock(CATEGORY_TREE_LOCK)))


async def find_category(
    uow: UnitOfWork, category_id: UUID, *, lock: bool = False
) -> Category | None:
    """Refresh a category by ID, optionally locking the row for an update."""
    return await uow.session.get(
        Category, category_id, with_for_update=lock, populate_existing=True
    )


async def find_category_by_slug(uow: UnitOfWork, slug: str) -> Category | None:
    """Look up a category by its exact normalized slug, regardless of visibility."""
    return (
        await uow.session.scalars(sa.select(Category).where(Category.slug == slug))
    ).one_or_none()


async def list_category_children(uow: UnitOfWork, parent_id: UUID | None) -> tuple[Category, ...]:
    """Return direct children in sibling order, or ordered roots when parent_id is None."""
    stmt = (
        sa.select(Category)
        .where(Category.parent_id == parent_id)
        .order_by(Category.position, Category.id)
    )
    return tuple((await uow.session.scalars(stmt.execution_options(populate_existing=True))).all())


def _walk(seed: ColumnElement[bool], *, upwards: bool = False, public_only: bool = False) -> CTE:
    """Build a recursive query from the seed, filtering each level for public walks."""
    cols = (Category.id, Category.parent_id)
    start = sa.select(*cols, sa.literal(1).label("depth")).where(seed)
    visible = sa.and_(Category.is_active.is_(True), Category.is_navigation_visible.is_(True))
    if public_only:
        start = start.where(visible)
    walk = start.cte("category_walk", recursive=True)
    link = Category.id == walk.c.parent_id if upwards else Category.parent_id == walk.c.id
    step = sa.select(*cols, walk.c.depth + 1).join(walk, link)
    if public_only:
        step = step.where(visible)
    return walk.union_all(step)


async def category_ancestors(uow: UnitOfWork, category_id: UUID) -> tuple[Category, ...]:
    """Strict ancestors, from the direct parent up to the root."""
    walk = _walk(Category.id == category_id, upwards=True)
    stmt = (
        sa.select(Category)
        .join(walk, Category.id == walk.c.id)
        .where(walk.c.depth > 1)
        .order_by(walk.c.depth)
    )
    return tuple((await uow.session.scalars(stmt)).all())


async def category_subtree_ids(uow: UnitOfWork, category_id: UUID) -> tuple[UUID, ...]:
    """Return the category and its descendants by increasing depth, then UUID."""
    walk = _walk(Category.id == category_id)
    return tuple(
        (await uow.session.scalars(sa.select(walk.c.id).order_by(walk.c.depth, walk.c.id))).all()
    )


async def subtree_height(uow: UnitOfWork, category_id: UUID) -> int:
    """Count levels on the longest path, returning one for a leaf or zero for a missing ID."""
    walk = _walk(Category.id == category_id)
    return int(await uow.session.scalar(sa.select(sa.func.max(walk.c.depth))) or 0)


async def category_tree(uow: UnitOfWork, *, public_only: bool) -> tuple[Category, ...]:
    """Load ordered rows from the roots, pruning hidden and inactive branches for public reads."""
    walk = _walk(Category.parent_id.is_(None), public_only=public_only)
    stmt = (
        sa.select(Category)
        .join(walk, Category.id == walk.c.id)
        .order_by(walk.c.depth, Category.parent_id, Category.position, Category.id)
        .execution_options(populate_existing=True)
    )
    return tuple((await uow.session.scalars(stmt)).all())


async def lock_product_slugs(uow: UnitOfWork) -> None:
    """Serialize reservations across both canonical slugs and aliases."""
    await uow.session.execute(sa.select(sa.func.pg_advisory_xact_lock(3_003_001)))


async def find_product(uow: UnitOfWork, product_id: UUID, *, lock: bool = False) -> Product | None:
    """Load fresh product state and optionally lock the row until commit."""
    return await uow.session.get(Product, product_id, with_for_update=lock, populate_existing=True)


def active_category_ids() -> CTE:
    """Walk from active roots through active children, independent of navigation placement."""
    active = sa.select(Category.id).where(Category.parent_id.is_(None), Category.is_active)
    tree = active.cte("active_product_categories", recursive=True)
    child = aliased(Category)
    return tree.union_all(
        sa.select(child.id).join(tree, child.parent_id == tree.c.id).where(child.is_active)
    )


def primary_is_active() -> ColumnElement[bool]:
    """Correlate a product with a reachable active primary category."""
    active = active_category_ids()
    return (
        sa.select(ProductCategory.product_id)
        .join(active, active.c.id == ProductCategory.category_id)
        .where(ProductCategory.product_id == Product.id, ProductCategory.is_primary)
        .exists()
    )


def public_product_condition(at: datetime) -> ColumnElement[bool]:
    """Build the shared SQL visibility predicate for storefront and collection queries."""
    now = require_utc(at)
    return sa.and_(
        Product.status == ProductStatus.PUBLISHED.value,
        Product.archived_at.is_(None),
        sa.or_(Product.publish_starts_at.is_(None), Product.publish_starts_at <= now),
        sa.or_(Product.publish_ends_at.is_(None), Product.publish_ends_at > now),
        primary_is_active(),
        active_variant_exists(),
    )


async def resolve_product_slug(
    uow: UnitOfWork,
    slug: str,
    *,
    public_at: datetime | None = None,
) -> tuple[Product, bool] | None:
    """Resolve an exact normalized slug and report whether it needs a canonical redirect."""
    alias = sa.select(ProductSlugAlias.product_id).where(ProductSlugAlias.slug == slug)
    stmt = sa.select(Product).where(sa.or_(Product.slug == slug, Product.id.in_(alias)))
    if public_at is not None:
        stmt = stmt.where(public_product_condition(public_at))
    product = (await uow.session.scalars(stmt)).one_or_none()
    return (product, product.slug != slug) if product is not None else None


async def replace_categories(uow: UnitOfWork, product_id: UUID, ids: tuple[UUID, ...]) -> None:
    """Replace category assignments under the caller's product and hierarchy locks."""
    await uow.session.execute(
        sa.delete(ProductCategory).where(ProductCategory.product_id == product_id)
    )
    uow.session.add_all(
        [
            ProductCategory(product_id=product_id, category_id=key, position=i, is_primary=i == 0)
            for i, key in enumerate(ids)
        ]
    )


async def replace_tags(uow: UnitOfWork, product_id: UUID, labels: tuple[str, ...]) -> None:
    """Reuse each canonical tag and atomically replace this product's links."""
    await uow.session.execute(sa.delete(ProductTag).where(ProductTag.product_id == product_id))
    for label in sorted(labels, key=str.casefold):
        name = label.casefold()
        await uow.session.execute(
            insert(Tag)
            .values(name=name, label=label)
            .on_conflict_do_nothing(index_elements=[Tag.name])
        )
        tag_id = (await uow.session.scalars(sa.select(Tag.id).where(Tag.name == name))).one()
        uow.session.add(ProductTag(product_id=product_id, tag_id=tag_id))


async def product_admin_view(uow: UnitOfWork, product: Product) -> product_schemas.ProductAdminView:
    """Load ordered assignments and reusable tag labels without ORM relationships."""
    ids = (
        await uow.session.scalars(
            sa.select(ProductCategory.category_id)
            .where(ProductCategory.product_id == product.id)
            .order_by(ProductCategory.position)
        )
    ).all()
    labels = (
        await uow.session.scalars(
            sa.select(Tag.label)
            .join(ProductTag, ProductTag.tag_id == Tag.id)
            .where(ProductTag.product_id == product.id)
            .order_by(Tag.name)
        )
    ).all()
    values = {key: getattr(product, key) for key in product_schemas.ProductContent.model_fields}
    return product_schemas.ProductAdminView(
        **values,
        id=product.id,
        slug=product.slug,
        status=ProductStatus(product.status),
        version=product.version,
        archived_at=product.archived_at,
        publish_starts_at=product.publish_starts_at,
        publish_ends_at=product.publish_ends_at,
        categories=(
            product_schemas.ProductCategories(primary=ids[0], secondary=tuple(ids[1:]))
            if ids
            else None
        ),
        tags=product_schemas.ProductTags(labels=tuple(labels)),
    )


async def lock_collections(uow: UnitOfWork) -> None:
    """Serialize collection writes, including reservations shared across collections."""
    await uow.session.execute(sa.select(sa.func.pg_advisory_xact_lock(3_002_001)))


async def find_collection(uow: UnitOfWork, key: UUID, *, lock: bool = False) -> Collection | None:
    """Get fresh state and optionally lock the collection until transaction end."""
    return await uow.session.get(Collection, key, with_for_update=lock, populate_existing=True)


def public_collection_condition(at: datetime) -> ColumnElement[bool]:
    """SQL visibility predicate shared by storefront collection queries."""
    now = require_utc(at)
    return sa.and_(
        Collection.status == CollectionStatus.PUBLISHED.value,
        sa.or_(Collection.publish_starts_at.is_(None), Collection.publish_starts_at <= now),
        sa.or_(Collection.publish_ends_at.is_(None), Collection.publish_ends_at > now),
    )


def _visible_members(
    key: UUID | InstrumentedAttribute[UUID], at: datetime
) -> sa.Select[tuple[UUID]]:
    """Select products eligible through both their own state and their membership window."""
    now = require_utc(at)
    return (
        sa.select(Product.id)
        .select_from(CollectionProduct)
        .join(Product, Product.id == CollectionProduct.product_id)
        .where(
            CollectionProduct.collection_id == key,
            public_product_condition(now),
            sa.or_(
                CollectionProduct.visible_starts_at.is_(None),
                CollectionProduct.visible_starts_at <= now,
            ),
            sa.or_(
                CollectionProduct.visible_ends_at.is_(None), CollectionProduct.visible_ends_at > now
            ),
        )
    )


async def has_publishable_member(uow: UnitOfWork, key: UUID, at: datetime) -> bool:
    """Check that at least one member is currently eligible for publication."""
    return bool(await uow.session.scalar(sa.select(_visible_members(key, at).exists())))


async def collection_members(uow: UnitOfWork, key: UUID) -> tuple[CollectionProduct, ...]:
    """Return all admin memberships, including scheduled and unpublished products."""
    stmt = (
        sa.select(CollectionProduct)
        .where(CollectionProduct.collection_id == key)
        .order_by(CollectionProduct.position, CollectionProduct.id)
        .execution_options(populate_existing=True)
    )
    return tuple(await uow.session.scalars(stmt))


async def public_collections(
    uow: UnitOfWork, at: datetime, *, homepage: bool = False
) -> tuple[product_schemas.CollectionSummary, ...]:
    """List visible collections, using explicit slot order on the homepage."""
    stmt = sa.select(Collection).where(public_collection_condition(at))
    if homepage:
        stmt = stmt.where(Collection.homepage_position.is_not(None)).order_by(
            Collection.homepage_position
        )
    rows = await uow.session.scalars(
        stmt.order_by(Collection.slug, Collection.id).execution_options(populate_existing=True)
    )
    return tuple(product_schemas.CollectionSummary.model_validate(row) for row in rows)


async def public_collection_view(
    uow: UnitOfWork, slug: str, at: datetime
) -> product_schemas.CollectionView | None:
    """Read a collection and eligible product IDs together in one database snapshot."""
    members = (
        _visible_members(Collection.id, at)
        .correlate(Collection)
        .add_columns(CollectionProduct.position.label("position"))
        .lateral("members")
    )
    stmt = (
        sa.select(Collection, members.c.id)
        .outerjoin(members, sa.true())
        .where(Collection.slug == slug, public_collection_condition(at))
        .order_by(members.c.position, members.c.id)
        .execution_options(populate_existing=True)
    )
    rows = (await uow.session.execute(stmt)).all()
    if not rows:
        return None
    collection = rows[0][0]
    summary = product_schemas.CollectionSummary.model_validate(collection)
    return product_schemas.CollectionView(
        **summary.model_dump(),
        description=collection.description,
        product_ids=tuple(key for _, key in rows if key is not None),
    )


async def lock_variant_matrix(uow: UnitOfWork, product_id: UUID) -> None:
    """Take a transaction advisory lock scoped to this product's option matrix."""
    await uow.session.execute(
        sa.select(
            sa.func.pg_advisory_xact_lock(
                sa.func.hashtextextended(sa.cast(f"catalogue.variant:{product_id}", sa.Text), 0)
            )
        )
    )


async def ordered_options(uow: UnitOfWork, key: UUID) -> tuple[ProductOption, ...]:
    """Load this product's option definitions in display order."""
    return tuple(
        await uow.session.scalars(
            sa.select(ProductOption)
            .where(ProductOption.product_id == key)
            .order_by(ProductOption.position)
        )
    )


async def ordered_values(uow: UnitOfWork, key: UUID) -> tuple[ProductOptionValue, ...]:
    """Load all product values grouped by option, then ordered by position."""
    return tuple(
        await uow.session.scalars(
            sa.select(ProductOptionValue)
            .where(ProductOptionValue.product_id == key)
            .order_by(ProductOptionValue.option_id, ProductOptionValue.position)
        )
    )


async def ordered_variants(uow: UnitOfWork, key: UUID) -> tuple[ProductVariant, ...]:
    """Load all variants for administration, including inactive rows."""
    return tuple(
        await uow.session.scalars(
            sa.select(ProductVariant)
            .where(ProductVariant.product_id == key)
            .order_by(ProductVariant.position)
        )
    )


def _complete_variant() -> ColumnElement[bool]:
    """Require one selection per product option; the composite FKs enforce ownership."""
    required = (
        sa.select(sa.func.count())
        .select_from(ProductOption)
        .where(ProductOption.product_id == ProductVariant.product_id)
        .correlate(ProductVariant)
        .scalar_subquery()
    )
    actual = (
        sa.select(sa.func.count())
        .select_from(VariantOptionValue)
        .where(VariantOptionValue.variant_id == ProductVariant.id)
        .correlate(ProductVariant)
        .scalar_subquery()
    )
    return actual == required


def active_variant_exists() -> ColumnElement[bool]:
    """Correlate a product with an active, complete variant."""
    return (
        sa.select(ProductVariant.id)
        .where(
            ProductVariant.product_id == Product.id, ProductVariant.is_active, _complete_variant()
        )
        .correlate(Product)
        .exists()
    )


async def option_views(uow: UnitOfWork, key: UUID) -> tuple[product_schemas.OptionView, ...]:
    """Build ordered option/choice projections without ORM relationships."""
    values = await ordered_values(uow, key)
    return tuple(
        product_schemas.OptionView(
            id=o.id,
            name=o.name,
            values=tuple(
                product_schemas.OptionValueView(id=v.id, value=v.value, swatch_hex=v.swatch_hex)
                for v in values
                if v.option_id == o.id
            ),
        )
        for o in await ordered_options(uow, key)
    )


async def variant_views(
    uow: UnitOfWork, key: UUID, *, public_at: datetime | None = None
) -> tuple[product_schemas.AdminVariantView, ...]:
    """Load ordered projections, restricting visibility when building a storefront result."""
    links = (
        sa.select(VariantOptionValue)
        .join(ProductOption, ProductOption.id == VariantOptionValue.option_id)
        .where(VariantOptionValue.product_id == key)
        .order_by(ProductOption.position)
    )
    stmt = (
        sa.select(ProductVariant)
        .where(ProductVariant.product_id == key)
        .order_by(ProductVariant.position)
    )
    if public_at is not None:
        stmt = stmt.join(Product, Product.id == ProductVariant.product_id).where(
            public_product_condition(public_at), ProductVariant.is_active, _complete_variant()
        )
    selections: dict[UUID, list[product_schemas.OptionSelectionInput]] = {}
    for link in await uow.session.scalars(links):
        selections.setdefault(link.variant_id, []).append(
            product_schemas.OptionSelectionInput(option_id=link.option_id, value_id=link.value_id)
        )
    return tuple(
        product_schemas.AdminVariantView(
            id=v.id,
            name=v.name,
            sku=v.sku,
            version=v.version,
            is_active=v.is_active,
            selections=tuple(selections.get(v.id, ())),
        )
        for v in await uow.session.scalars(stmt)
    )


async def public_variant_views(
    uow: UnitOfWork, key: UUID, at: datetime
) -> tuple[product_schemas.VariantView, ...]:
    """Project public fields only after applying product and variant visibility."""
    return tuple(
        product_schemas.VariantView(id=v.id, name=v.name, selections=v.selections)
        for v in await variant_views(uow, key, public_at=at)
    )


async def navigation(uow: UnitOfWork) -> tuple[product_schemas.CategoryNode, ...]:
    """Build ordered public nodes and breadcrumbs while pruning whole hidden branches."""
    children: dict[UUID | None, list[Category]] = defaultdict(list)
    for row in await category_tree(uow, public_only=True):
        children[row.parent_id].append(row)

    def node(
        row: Category, trail: tuple[product_schemas.CategoryBreadcrumb, ...]
    ) -> product_schemas.CategoryNode:
        """Extend the parent's breadcrumb trail by this node."""
        crumb = product_schemas.CategoryBreadcrumb(slug=row.slug, name=row.name)
        path = (*trail, crumb)
        return product_schemas.CategoryNode(
            slug=row.slug,
            name=row.name,
            breadcrumbs=path,
            children=tuple(node(child, path) for child in children[row.id]),
        )

    return tuple(node(root, ()) for root in children[None])


def _variant_matches(query: CatalogueQuery) -> ColumnElement[bool]:
    """Require every requested choice on one eligible variant of the product."""
    match = sa.select(ProductVariant.id).where(
        ProductVariant.product_id == Product.id, ProductVariant.is_active, _complete_variant()
    )
    picks = (
        sa.select(VariantOptionValue.id)
        .join(ProductOptionValue, ProductOptionValue.id == VariantOptionValue.value_id)
        .join(ProductOption, ProductOption.id == VariantOptionValue.option_id)
        .where(VariantOptionValue.variant_id == ProductVariant.id)
        .correlate(ProductVariant)
    )
    for value_id in query.option_value:
        match = match.where(picks.where(VariantOptionValue.value_id == value_id).exists())
    for name, choices in (("colour", query.colour), ("size", query.size), ("length", query.length)):
        if choices:
            match = match.where(
                picks.where(
                    ProductOption.normalized_name == name,
                    ProductOptionValue.normalized_value.in_(choices),
                ).exists()
            )
    return match.correlate(Product).exists()


def _discovery_rows(query: CatalogueQuery, now: datetime) -> sa.Select[tuple[UUID, str, str, str]]:
    """Select public cards and apply indexed search, product filters and editorial ordering."""
    stmt = sa.select(Product.id, Product.slug, Product.name, Product.short_description).where(
        public_product_condition(now)
    )
    tags = (
        sa.select(Tag.id)
        .join(ProductTag, ProductTag.tag_id == Tag.id)
        .where(ProductTag.product_id == Product.id)
        .correlate(Product)
    )
    visible_tree = _walk(Category.parent_id.is_(None), public_only=True)
    categories = (
        sa.select(Category.id)
        .join(ProductCategory, ProductCategory.category_id == Category.id)
        .where(
            ProductCategory.product_id == Product.id, Category.id.in_(sa.select(visible_tree.c.id))
        )
        .correlate(Product)
    )
    members = (
        sa.select(CollectionProduct.position)
        .join(Collection, Collection.id == CollectionProduct.collection_id)
        .where(
            CollectionProduct.product_id == Product.id,
            public_collection_condition(now),
            sa.or_(
                CollectionProduct.visible_starts_at.is_(None),
                CollectionProduct.visible_starts_at <= now,
            ),
            sa.or_(
                CollectionProduct.visible_ends_at.is_(None), CollectionProduct.visible_ends_at > now
            ),
        )
        .correlate(Product)
    )
    if query.q:
        needle = sa.func.plainto_tsquery(sa.literal_column("'simple'::regconfig"), query.q)
        stmt = stmt.where(
            sa.or_(
                search_vector(
                    Product.name.expression,
                    Product.short_description.expression,
                    Product.description.expression,
                ).bool_op("@@")(needle),
                tags.where(search_vector(Tag.name.expression).bool_op("@@")(needle)).exists(),
                categories.where(
                    search_vector(Category.name.expression).bool_op("@@")(needle)
                ).exists(),
                members.where(
                    search_vector(Collection.title.expression).bool_op("@@")(needle)
                ).exists(),
            )
        )
    if query.category:
        seed = sa.select(Category.id).where(
            Category.slug.in_(query.category), Category.id.in_(sa.select(visible_tree.c.id))
        )
        descendants = seed.cte("selected_categories", recursive=True)
        descendants = descendants.union(
            sa.select(Category.id)
            .join(descendants, Category.parent_id == descendants.c.id)
            .where(Category.is_active, Category.is_navigation_visible)
        )
        stmt = stmt.where(categories.where(Category.id.in_(sa.select(descendants.c.id))).exists())
    if query.collection:
        members = members.where(Collection.slug.in_(query.collection))
        stmt = stmt.where(members.exists())
    if query.tag:
        stmt = stmt.where(tags.where(Tag.name.in_(query.tag)).exists())
    if query.option_value or query.colour or query.size or query.length:
        stmt = stmt.where(_variant_matches(query))
    if query.season:
        stmt = stmt.where(sa.func.lower(Product.season).in_(query.season))
    flags = {
        "new": Product.is_new,
        "limited": Product.is_limited,
        "exclusive": Product.is_exclusive,
    }
    for label in query.label:
        stmt = stmt.where(flags[label])
    published_event = (
        sa.select(sa.func.max(AuditRecord.occurred_at))
        .where(
            AuditRecord.target_id == Product.id, AuditRecord.action == "catalogue.product_published"
        )
        .correlate(Product)
        .scalar_subquery()
    )
    published_at = sa.func.greatest(published_event, Product.publish_starts_at)
    if query.created_from is not None:
        stmt = stmt.where(Product.created_at >= query.created_from)
    if query.created_before is not None:
        stmt = stmt.where(Product.created_at < query.created_before)
    if query.published_from is not None:
        stmt = stmt.where(published_at >= query.published_from)
    if query.published_before is not None:
        stmt = stmt.where(published_at < query.published_before)
    if query.sort == "newest":
        stmt = stmt.order_by(published_at.desc().nulls_last())
    else:
        rank = members.order_by(
            Collection.homepage_position.asc().nulls_last(),
            Collection.slug,
            CollectionProduct.position,
        ).limit(1)
        if not query.collection:
            rank = rank.where(Collection.homepage_position.is_not(None))
        slot = rank.with_only_columns(Collection.homepage_position, maintain_column_froms=True)
        stmt = stmt.order_by(
            slot.scalar_subquery().asc().nulls_last(), rank.scalar_subquery().asc().nulls_last()
        )
    return stmt.order_by(Product.id)


async def search_products(
    uow: UnitOfWork, query: CatalogueQuery, now: datetime
) -> product_schemas.CataloguePage[product_schemas.ProductSummary]:
    """Count and page distinct public products without join-induced duplicates."""
    stmt = _discovery_rows(query, now)
    total = await uow.session.scalar(
        sa.select(sa.func.count()).select_from(stmt.order_by(None).subquery())
    )
    rows = await uow.session.execute(
        stmt.offset((query.page - 1) * query.page_size).limit(query.page_size)
    )
    return product_schemas.CataloguePage[product_schemas.ProductSummary](
        items=tuple(
            product_schemas.ProductSummary(id=key, slug=slug, name=name, short_description=summary)
            for key, slug, name, summary in rows
        ),
        page=query.page,
        page_size=query.page_size,
        total=total or 0,
    )


async def storefront_product(
    uow: UnitOfWork, slug: str, now: datetime
) -> product_schemas.ProductDetail | product_schemas.CanonicalProduct:
    """Resolve aliases only for visible products and expose active selections."""
    resolved = await resolve_product_slug(uow, slug, public_at=now)
    if resolved is None:
        raise ProductNotFoundError()
    row, alias = resolved
    if alias:
        return product_schemas.CanonicalProduct(slug=row.slug)
    variants = await public_variant_views(uow, row.id, now)
    usable = {s.value_id for variant in variants for s in variant.selections}
    options = tuple(
        o.model_copy(update={"values": tuple(v for v in o.values if v.id in usable)})
        for o in await option_views(uow, row.id)
    )
    return product_schemas.ProductDetail(
        id=row.id,
        slug=row.slug,
        name=row.name,
        short_description=row.short_description,
        description=row.description,
        material=row.material,
        care_instructions=row.care_instructions,
        fit_notes=row.fit_notes,
        options=options,
        variants=variants,
    )
