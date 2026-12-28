from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from redis.asyncio import Redis

from ekumidayomi.api.v1.auth import CurrentActor, Uow
from ekumidayomi.api.v1.registration import Config
from ekumidayomi.cache.client import CacheClient
from ekumidayomi.catalogue import admin_service
from ekumidayomi.catalogue import schemas as catalogue_schemas
from ekumidayomi.catalogue.cache import CatalogueCleanup
from ekumidayomi.catalogue.ports import VariantReferenceChecker
from ekumidayomi.core.settings import Settings

router = APIRouter(prefix="/admin/catalogue", tags=["admin-catalogue"])


def get_admin_context(
    request: Request, response: Response, uow: Uow, actor: CurrentActor, config: Config
) -> admin_service.AdminContext:
    """Share the same request-scoped UoW as session resolution."""
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        redis = cast(Redis, request.app.state.redis)
        settings = cast(Settings, request.app.state.settings)
        uow.session.info["catalogue_cleanup"] = CatalogueCleanup(
            CacheClient[object](redis, fail_open=True), settings.app_env.value
        )
    response.headers["Cache-Control"] = "private, no-store"
    return admin_service.AdminContext(
        uow,
        actor,
        config,
        cast(VariantReferenceChecker, request.app.state.variant_reference_checker),
        request.state.request_id,
    )


Context = Annotated[admin_service.AdminContext, Depends(get_admin_context)]


@router.get("/categories", status_code=status.HTTP_200_OK)
async def list_categories(
    query: Annotated[catalogue_schemas.AdminSearch, Query()], ctx: Context
) -> catalogue_schemas.CataloguePage[catalogue_schemas.AdminRow]:
    """List categories across the admin catalogue, including inactive categories.

    Filter by exact ID or slug. Each row includes the category's current version for edits.
    """
    return await admin_service.list_categories(ctx, query)


@router.get("/collections", status_code=status.HTTP_200_OK)
async def list_collections(
    query: Annotated[catalogue_schemas.AdminSearch, Query()], ctx: Context
) -> catalogue_schemas.CataloguePage[catalogue_schemas.AdminRow]:
    """Browse draft, published, and archived collections in a paginated list.

    Use an exact ID or slug to find a collection and retrieve its current edit version.
    """
    return await admin_service.list_collections(ctx, query)


@router.get("/products", status_code=status.HTTP_200_OK)
async def list_products(
    query: Annotated[catalogue_schemas.AdminProductSearch, Query()], ctx: Context
) -> catalogue_schemas.CataloguePage[catalogue_schemas.AdminRow]:
    """Find products across all publication states by ID, canonical slug, or variant SKU.

    An exact SKU match returns the product that owns the variant. Each row includes the
    product version.
    """
    return await admin_service.list_products(ctx, query)


@router.post("/categories", status_code=status.HTTP_201_CREATED)
async def create_category(
    body: catalogue_schemas.CategoryCreate,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Create a category at a chosen position in the navigation hierarchy.

    Supply a parent ID to create a child, or leave it empty to create a root category. Returns
    the new category ID.
    """
    return await admin_service.create_category(ctx, body)


@router.put("/categories/order", status_code=status.HTTP_204_NO_CONTENT)
async def reorder_categories(
    body: catalogue_schemas.CategoryReorder,
    ctx: Context,
) -> Response:
    """Set the display order of all categories that share a parent.

    Send every sibling ID and its observed version in the desired order. The entire reorder
    succeeds or fails together.
    """
    await admin_service.reorder_categories(ctx, body)
    return Response(
        status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "private, no-store"}
    )


@router.patch("/categories/{category_id}", status_code=status.HTTP_200_OK)
async def update_category(
    category_id: UUID,
    body: catalogue_schemas.CategoryUpdate,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Edit the supplied category fields at the observed version.

    Omitted fields keep their current values. Set the description to null to clear it.
    """
    return await admin_service.update_category(ctx, category_id, body)


@router.put("/categories/{category_id}/placement", status_code=status.HTTP_200_OK)
async def move_category(
    category_id: UUID,
    body: catalogue_schemas.CategoryMove,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Move a category and its subtree to a new parent and sibling position.

    A null parent moves it to the root. The move must preserve the depth limit and cannot
    place a category inside its own subtree.
    """
    return await admin_service.move_category(ctx, category_id, body)


@router.put("/categories/{category_id}/activation", status_code=status.HTTP_200_OK)
async def activate_category(
    category_id: UUID,
    body: catalogue_schemas.CategoryActivation,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Enable or disable a category at the observed version.

    Disabling a category also hides its branch from public navigation. Deactivation requires
    recent reauthentication.
    """
    return await admin_service.activate_category(ctx, category_id, body)


@router.post("/collections", status_code=status.HTTP_201_CREATED)
async def create_collection(
    body: catalogue_schemas.CollectionCreate,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Create a draft collection with a title, unique slug, and optional editorial copy.

    Returns the collection ID for adding products, arranging them, and preparing the
    collection for publication.
    """
    return await admin_service.create_collection(ctx, body)


@router.put("/collections/homepage/order", status_code=status.HTTP_204_NO_CONTENT)
async def reorder_homepage(
    body: catalogue_schemas.HomepageOrder,
    ctx: Context,
) -> Response:
    """Set the display order of the currently featured homepage collections.

    Send all featured collection IDs in the desired order, with the observed version of each
    collection.
    """
    await admin_service.reorder_homepage(ctx, body)
    return Response(
        status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "private, no-store"}
    )


@router.patch("/collections/{collection_id}", status_code=status.HTTP_200_OK)
async def edit_collection(
    collection_id: UUID,
    body: catalogue_schemas.CollectionUpdate,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Update selected editorial fields on a collection at the observed version.

    Send only the fields to change. Optional descriptions can be cleared explicitly with null.
    """
    return await admin_service.edit_collection(ctx, collection_id, body)


@router.put("/collections/{collection_id}/homepage", status_code=status.HTTP_200_OK)
async def place_collection(
    collection_id: UUID,
    body: catalogue_schemas.HomepagePlacement,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Assign a collection to an available homepage position.

    Set the position to null to withdraw the homepage placement while retaining the collection
    and its memberships.
    """
    return await admin_service.place_collection(ctx, collection_id, body)


@router.put("/collections/{collection_id}/schedule", status_code=status.HTTP_200_OK)
async def schedule_collection(
    collection_id: UUID,
    body: catalogue_schemas.CollectionSchedule,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Set or clear the time window for a collection's public visibility.

    The start is inclusive and the end is exclusive. A scheduled draft still requires
    publication.
    """
    return await admin_service.schedule_collection(ctx, collection_id, body)


@router.post("/collections/{collection_id}/publish", status_code=status.HTTP_200_OK)
async def publish_collection(
    collection_id: UUID,
    body: catalogue_schemas.ObservedVersion,
    ctx: Context,
) -> catalogue_schemas.PublishedResource:
    """Publish a draft collection that contains a currently visible product.

    Requires recent reauthentication and publication permission. Success returns the new
    version. A 422 response identifies the unmet membership requirement.
    """
    return await admin_service.publish_collection(ctx, collection_id, body)


@router.post("/collections/{collection_id}/unpublish", status_code=status.HTTP_200_OK)
async def unpublish_collection(
    collection_id: UUID,
    body: catalogue_schemas.ObservedVersion,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Return a published collection to draft so it leaves the storefront.

    Its member products retain their individual publication states and can still appear
    elsewhere.
    """
    return await admin_service.unpublish_collection(ctx, collection_id, body)


@router.post("/collections/{collection_id}/archive", status_code=status.HTTP_200_OK)
async def archive_collection(
    collection_id: UUID,
    body: catalogue_schemas.ObservedVersion,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Retire a collection from editing and release its homepage position.

    Requires recent reauthentication. Products belonging to the collection keep their own
    catalogue records.
    """
    return await admin_service.archive_collection(ctx, collection_id, body)


@router.post("/collections/{collection_id}/members", status_code=status.HTTP_200_OK)
async def add_member(
    collection_id: UUID,
    body: catalogue_schemas.CollectionMembershipInput,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Place a product in a collection at an available editorial position.

    Supply the product ID, the collection's observed version, and any membership visibility
    window. Returns the collection ID.
    """
    return await admin_service.add_member(ctx, collection_id, body)


@router.put("/collections/{collection_id}/members/order", status_code=status.HTTP_200_OK)
async def reorder_members(
    collection_id: UUID,
    body: catalogue_schemas.CollectionReorder,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Set the editorial order of every product membership in a collection.

    Send membership IDs from the collection editor in the desired order, together with the
    collection's observed version.
    """
    return await admin_service.reorder_members(ctx, collection_id, body)


@router.put(
    "/collections/{collection_id}/members/{member_id}/schedule", status_code=status.HTTP_200_OK
)
async def schedule_member(
    collection_id: UUID,
    member_id: UUID,
    body: catalogue_schemas.CollectionSchedule,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Set the visibility window for one product's membership in a collection.

    Use the membership ID from the collection editor. This window controls placement in this
    collection independently of the product's own schedule.
    """
    return await admin_service.schedule_member(ctx, collection_id, member_id, body)


@router.delete(
    "/collections/{collection_id}/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def remove_member(
    collection_id: UUID,
    member_id: UUID,
    body: catalogue_schemas.ObservedVersion,
    ctx: Context,
) -> Response:
    """Remove one product's membership from a collection.

    Supply the membership ID and the observed collection version. The product remains
    available for use in other collections.
    """
    await admin_service.remove_member(ctx, collection_id, member_id, body)
    return Response(
        status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "private, no-store"}
    )


@router.post("/products", status_code=status.HTTP_201_CREATED)
async def create_product(
    body: catalogue_schemas.ProductCreate,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Create a draft product with its canonical slug, merchandising copy, and primary category.

    Secondary categories and tags are optional. Returns the new product ID for configuring
    options and variants.
    """
    return await admin_service.create_product(ctx, body)


@router.patch("/products/{product_id}", status_code=status.HTTP_200_OK)
async def edit_product(
    product_id: UUID,
    body: catalogue_schemas.ProductEdit,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Patch the supplied merchandising fields on an editable product.

    Send the version shown in the product editor. A stale version returns 409 so the editor
    can reload before resubmitting.
    """
    return await admin_service.edit_product(ctx, product_id, body)


@router.put("/products/{product_id}/slug", status_code=status.HTTP_200_OK)
async def change_product_slug(
    product_id: UUID,
    body: catalogue_schemas.SlugChange,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Assign a new canonical storefront slug to a product.

    The old slug becomes a redirect alias. The replacement must be available across both
    canonical slugs and historical aliases.
    """
    return await admin_service.change_product_slug(ctx, product_id, body)


@router.put("/products/{product_id}/categories", status_code=status.HTTP_200_OK)
async def categorize_product(
    product_id: UUID,
    body: catalogue_schemas.CategoryAssignment,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Replace the product's primary and secondary category assignments.

    Supply one primary category and the desired ordered secondary categories. Each assigned
    category must be reachable through an active branch.
    """
    return await admin_service.categorize_product(ctx, product_id, body)


@router.put("/products/{product_id}/tags", status_code=status.HTTP_200_OK)
async def tag_product(
    product_id: UUID,
    body: catalogue_schemas.TagAssignment,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Replace the product's complete set of merchandising tags.

    Send every label to retain. An empty list clears the product's tag assignments.
    """
    return await admin_service.tag_product(ctx, product_id, body)


@router.put("/products/{product_id}/schedule", status_code=status.HTTP_200_OK)
async def schedule_product(
    product_id: UUID,
    body: catalogue_schemas.ProductSchedule,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Set or clear the time window in which a published product can appear.

    The start is inclusive and the end is exclusive. Scheduling a draft preserves its draft
    status.
    """
    return await admin_service.schedule_product(ctx, product_id, body)


@router.post("/products/{product_id}/publish", status_code=status.HTTP_200_OK)
async def publish_product(
    product_id: UUID,
    body: catalogue_schemas.ObservedVersion,
    ctx: Context,
) -> catalogue_schemas.PublishedResource:
    """Publish a draft once its copy, primary category, and active variant meet publication rules.

    Requires recent reauthentication and publication permission. Success returns the new
    version. On 422, error.details.missing identifies what the editor must fix.
    """
    return await admin_service.publish_product(ctx, product_id, body)


@router.post("/products/{product_id}/unpublish", status_code=status.HTTP_200_OK)
async def unpublish_product(
    product_id: UUID,
    body: catalogue_schemas.ObservedVersion,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Return a published product to draft and clear its publication window.

    The product ID, options, and variants remain available for editing and later
    republication.
    """
    return await admin_service.unpublish_product(ctx, product_id, body)


@router.post("/products/{product_id}/archive", status_code=status.HTTP_200_OK)
async def archive_product(
    product_id: UUID,
    body: catalogue_schemas.ObservedVersion,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Retire a product from storefront discovery and further catalogue edits.

    Archival clears its publication window and preserves its identity and historical slugs.
    Requires recent reauthentication.
    """
    return await admin_service.archive_product(ctx, product_id, body)


@router.post("/products/{product_id}/duplicate", status_code=status.HTTP_201_CREATED)
async def duplicate_product(
    product_id: UUID,
    body: catalogue_schemas.DuplicateProduct,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Create a new draft from an existing product using a new name and slug.

    Select which categories, tags, merchandising copy, and option definitions to copy. The
    draft starts with no variants, SKUs, historical aliases, or publication schedule.
    """
    return await admin_service.duplicate_product(ctx, product_id, body)


@router.post("/products/{product_id}/options", status_code=status.HTTP_201_CREATED)
async def create_option(
    product_id: UUID,
    body: catalogue_schemas.OptionWrite,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Append an option definition, such as size or colour, to a product.

    Create option definitions before adding variants. Returns the new option ID for adding its
    ordered values.
    """
    return await admin_service.create_option(ctx, product_id, body)


@router.put("/products/{product_id}/options/order", status_code=status.HTTP_204_NO_CONTENT)
async def reorder_options(
    product_id: UUID,
    body: catalogue_schemas.CatalogueOrder,
    ctx: Context,
) -> Response:
    """Set the order in which a product's option selectors appear.

    Send the complete set of option IDs in the desired order and the observed product version.
    """
    await admin_service.reorder_options(ctx, product_id, body)
    return Response(
        status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "private, no-store"}
    )


@router.put("/products/{product_id}/options/{option_id}", status_code=status.HTTP_200_OK)
async def edit_option(
    product_id: UUID,
    option_id: UUID,
    body: catalogue_schemas.OptionWrite,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Rename an existing product option while preserving its ID and configured values.

    The normalized name must be unique among this product's options.
    """
    return await admin_service.edit_option(ctx, product_id, option_id, body)


@router.post(
    "/products/{product_id}/options/{option_id}/values", status_code=status.HTTP_201_CREATED
)
async def create_value(
    product_id: UUID,
    option_id: UUID,
    body: catalogue_schemas.OptionValueWrite,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Append a selectable value to one product option, such as Navy under Colour.

    The value may include a colour swatch. Returns the new value ID for building variant
    selections.
    """
    return await admin_service.create_value(ctx, product_id, option_id, body)


@router.put(
    "/products/{product_id}/options/{option_id}/values/order",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def reorder_values(
    product_id: UUID,
    option_id: UUID,
    body: catalogue_schemas.CatalogueOrder,
    ctx: Context,
) -> Response:
    """Set the display order of the values belonging to one option.

    Send all value IDs for that option and the observed product version. Other options retain
    their ordering.
    """
    await admin_service.reorder_values(ctx, product_id, option_id, body)
    return Response(
        status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "private, no-store"}
    )


@router.put(
    "/products/{product_id}/options/{option_id}/values/{value_id}", status_code=status.HTTP_200_OK
)
async def edit_value(
    product_id: UUID,
    option_id: UUID,
    value_id: UUID,
    body: catalogue_schemas.OptionValueWrite,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Replace the label and optional colour swatch for an existing option value.

    The value keeps its ID, so variants that select it continue to reference the same choice.
    """
    return await admin_service.edit_value(ctx, product_id, option_id, value_id, body)


@router.post("/products/{product_id}/variants", status_code=status.HTTP_201_CREATED)
async def create_variant(
    product_id: UUID,
    body: catalogue_schemas.VariantCreate,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Create a variant with a globally unique SKU and one selected value per product option.

    The selection must be unique within the product. A product with no options can have one
    default combination.
    """
    return await admin_service.create_variant(ctx, product_id, body)


@router.put("/products/{product_id}/variants/order", status_code=status.HTTP_204_NO_CONTENT)
async def reorder_variants(
    product_id: UUID,
    body: catalogue_schemas.CatalogueOrder,
    ctx: Context,
) -> Response:
    """Set the display order of all variants belonging to a product.

    Send every variant ID in the desired order, including inactive variants, with the observed
    product version.
    """
    await admin_service.reorder_variants(ctx, product_id, body)
    return Response(
        status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "private, no-store"}
    )


@router.post("/products/{product_id}/variants/matrix", status_code=status.HTTP_200_OK)
async def generate_matrix(
    product_id: UUID,
    body: catalogue_schemas.VariantMatrixInput,
    ctx: Context,
) -> tuple[catalogue_schemas.ResourceId, ...]:
    """Create the missing variants in the product's option-value combinations.

    Existing combinations are skipped. SKUs are generated from the supplied prefix. Returns
    the IDs created, or an empty list when every combination already exists.
    """
    return await admin_service.generate_matrix(ctx, product_id, body)


@router.put("/products/{product_id}/variants/{variant_id}", status_code=status.HTTP_200_OK)
async def rename_variant(
    product_id: UUID,
    variant_id: UUID,
    body: catalogue_schemas.VariantRename,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Set or clear a variant-specific display name.

    Supply the observed product and variant versions. Send a null name to clear the override.
    """
    return await admin_service.rename_variant(ctx, product_id, variant_id, body)


@router.put(
    "/products/{product_id}/variants/{variant_id}/activation", status_code=status.HTTP_200_OK
)
async def activate_variant(
    product_id: UUID,
    variant_id: UUID,
    body: catalogue_schemas.VariantActivation,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Enable or disable a variant for storefront selection.

    Supply both edit versions. Deactivation requires recent reauthentication and must leave a
    published product with at least one complete active variant.
    """
    return await admin_service.activate_variant(ctx, product_id, variant_id, body)


@router.put("/products/{product_id}/variants/{variant_id}/sku", status_code=status.HTTP_200_OK)
async def change_sku(
    product_id: UUID,
    variant_id: UUID,
    body: catalogue_schemas.VariantSkuChange,
    ctx: Context,
) -> catalogue_schemas.ResourceId:
    """Replace a variant's SKU after recent reauthentication.

    Supply both edit versions and a globally unique replacement. A recorded order reference
    prevents changing the existing SKU.
    """
    return await admin_service.change_sku(ctx, product_id, variant_id, body)


@router.get("/categories/{category_id}", status_code=status.HTTP_200_OK)
async def category_editor(category_id: UUID, ctx: Context) -> catalogue_schemas.CategoryView:
    """Load one category's editable fields, parent, sibling position, and current version.

    Use the returned version when editing, moving, or changing the category's active state.
    """
    return await admin_service.category_editor(ctx, category_id)


@router.get("/collections/{collection_id}", status_code=status.HTTP_200_OK)
async def collection_editor(
    collection_id: UUID, ctx: Context
) -> catalogue_schemas.CollectionEditor:
    """Load a collection's editorial fields, lifecycle, and complete ordered membership list.

    Each membership carries its own ID, product ID, position, and visibility window, including
    placements currently hidden from customers.
    """
    return await admin_service.collection_editor(ctx, collection_id)


@router.get("/products/{product_id}", status_code=status.HTTP_200_OK)
async def product_editor(product_id: UUID, ctx: Context) -> catalogue_schemas.ProductEditor:
    """Load a product's merchandising fields, ordered options, and variants for editing.

    Includes inactive variants, SKUs, and the product and variant versions needed for
    subsequent edits.
    """
    return await admin_service.product_editor(ctx, product_id)


@router.get("/products/{product_id}/preview", status_code=status.HTTP_200_OK)
async def preview(product_id: UUID, ctx: Context) -> catalogue_schemas.ProductPreview:
    """Preview how a product's current content and active selections would appear on the storefront.

    Available for drafts and scheduled products. The private response includes lifecycle and
    schedule information and must not be stored in public caches.
    """
    return await admin_service.preview(ctx, product_id)
