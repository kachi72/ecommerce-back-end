from datetime import timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from ekumidayomi.audit.model import AuditRecord
from ekumidayomi.auth.model import AuthSession
from ekumidayomi.auth.settings import AuthSettings
from ekumidayomi.catalogue import admin_service, errors, repository, schemas
from ekumidayomi.catalogue.dependencies import get_variant_reference_checker
from ekumidayomi.catalogue.model import ProductSlugAlias, ProductVariant
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.tests.integration.catalogue.test_categories import admin
from ekumidayomi.users.errors import PermissionDeniedError, ReauthenticationRequiredError
from ekumidayomi.users.model import Role, User


async def test_duplicate_preview_and_publication(database_connection: AsyncConnection) -> None:
    """Prove opt-in copying, sanitized evidence, draft isolation and publication readiness."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    async with SqlAlchemyUnitOfWork(factory) as uow:
        actor = await admin(uow)
        ctx = admin_service.AdminContext(
            uow, actor, AuthSettings(), get_variant_reference_checker(), "admin-test"
        )
        category = await admin_service.create_category(
            ctx, schemas.CategoryCreate(slug="dresses", name="Dresses", position=0)
        )
        product = await admin_service.create_product(
            ctx,
            schemas.ProductCreate(
                name="Original",
                slug="original",
                short_description="Linen",
                description="Summer dress",
                categories=schemas.ProductCategories(primary=category.id),
                tags=schemas.ProductTags(labels=("Summer",)),
            ),
        )
        option = await admin_service.create_option(
            ctx, product.id, schemas.OptionWrite(expected_version=1, name="Size")
        )
        value = await admin_service.create_value(
            ctx, product.id, option.id, schemas.OptionValueWrite(expected_version=2, value="M")
        )
        await admin_service.create_variant(
            ctx,
            product.id,
            schemas.VariantCreate(
                expected_version=3,
                sku="ORIG-M",
                selections=(schemas.OptionSelectionInput(option_id=option.id, value_id=value.id),),
            ),
        )
        published = await admin_service.publish_product(
            ctx, product.id, schemas.ObservedVersion(expected_version=4)
        )
        assert published.version == 5 and not published.missing
        copy = await admin_service.duplicate_product(
            ctx,
            product.id,
            schemas.DuplicateProduct(
                expected_version=5,
                name="Copy",
                slug="copy",
                copy_categories=True,
                copy_tags=True,
                copy_options=True,
                copy_content=True,
            ),
        )
        editor = await admin_service.product_editor(ctx, copy.id)
        assert copy.id != product.id and editor.product.status == "draft"
        assert editor.product.description == "Summer dress"
        assert editor.product.categories is not None
        assert editor.product.categories.primary == category.id and editor.product.tags.labels == (
            "Summer",
        )
        assert editor.options[0].id != option.id and editor.options[0].values[0].id != value.id
        assert not editor.variants and editor.product.publish_starts_at is None
        assert not await uow.session.scalar(
            sa.select(sa.exists().where(ProductSlugAlias.product_id == copy.id))
        )
        assert not await uow.session.scalar(
            sa.select(sa.exists().where(ProductVariant.product_id == copy.id))
        )
        assert await repository.resolve_product_slug(uow, "copy", public_at=utc_now()) is None
        assert (await admin_service.preview(ctx, copy.id)).product.slug == "copy"
        evidence = (
            await uow.session.scalars(
                sa.select(AuditRecord).where(AuditRecord.target_id == copy.id)
            )
        ).one()
        assert evidence.action == "catalogue.product_duplicated"
        assert evidence.metadata_ == {"source_product_id": str(product.id)}
        bare = await admin_service.duplicate_product(
            ctx,
            product.id,
            schemas.DuplicateProduct(expected_version=5, name="Blank", slug="blank"),
        )
        bare_editor = await admin_service.product_editor(ctx, bare.id)
        assert (
            bare_editor.product.categories is None and bare_editor.product.short_description == ""
        )
        assert not bare_editor.options and not bare_editor.product.tags.labels
        bare_id, source_id = bare.id, product.id
        with pytest.raises(errors.ProductNotReadyError) as exc:
            await admin_service.publish_product(
                ctx, bare.id, schemas.ObservedVersion(expected_version=1)
            )
        assert exc.value.details["missing"] == sorted(
            {
                "primary_category",
                "variant",
                "short_description",
                "description",
            }
        )
        await uow.rollback()
        assert not await uow.session.scalar(
            sa.select(
                sa.exists().where(
                    AuditRecord.target_id == bare_id,
                    AuditRecord.action == "catalogue.product_published",
                )
            )
        )
        await admin_service.unpublish_product(
            ctx, source_id, schemas.ObservedVersion(expected_version=5)
        )
        await admin_service.archive_product(
            ctx, source_id, schemas.ObservedVersion(expected_version=6)
        )
        with pytest.raises(errors.ProductArchivedError):
            await admin_service.edit_product(
                ctx, source_id, schemas.ProductEdit(expected_version=7, name="Again")
            )


async def test_admin_policy_uses_durable_state(database_connection: AsyncConnection) -> None:
    """Deny a stale session and an actor whose stored role has changed."""
    async with SqlAlchemyUnitOfWork(
        async_sessionmaker(database_connection, expire_on_commit=False)
    ) as uow:
        actor = await admin(uow)
        ctx = admin_service.AdminContext(
            uow, actor, AuthSettings(), get_variant_reference_checker(), "policy"
        )
        await uow.session.execute(
            sa.update(AuthSession)
            .where(AuthSession.id == actor.session_id)
            .values(
                created_at=utc_now() - timedelta(hours=2),
                authenticated_at=utc_now() - timedelta(hours=1),
            )
        )
        await uow.commit()
        with pytest.raises(ReauthenticationRequiredError):
            await admin_service.archive_product(
                ctx, uuid4(), schemas.ObservedVersion(expected_version=1)
            )
        await uow.rollback()
        await uow.session.execute(
            sa.update(User).where(User.id == actor.user_id).values(role=Role.CUSTOMER.value)
        )
        await uow.commit()
        with pytest.raises(PermissionDeniedError):
            await admin_service.preview(ctx, uuid4())
        await uow.rollback()
        assert not await uow.session.scalar(
            sa.select(sa.exists().where(AuditRecord.correlation_id == "policy"))
        )
