from typing import Annotated, cast

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from redis.asyncio import Redis

from ekumidayomi.cache.client import CacheClient
from ekumidayomi.catalogue import schemas as catalogue_schemas
from ekumidayomi.catalogue.read_service import CatalogueReader
from ekumidayomi.core.observability import Metrics
from ekumidayomi.core.settings import Settings
from ekumidayomi.db.dependencies import get_redis, get_unit_of_work
from ekumidayomi.db.uow import UnitOfWork

router = APIRouter(prefix="/catalogue", tags=["catalogue"])


async def get_reader(
    request: Request,
    uow: Annotated[UnitOfWork, Depends(get_unit_of_work)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> CatalogueReader:
    """Wrap the application-owned Redis connection and bind the request UoW."""
    settings = cast(Settings, request.app.state.settings)
    return await CatalogueReader.open(
        uow,
        CacheClient[object](redis, fail_open=True),
        settings.app_env.value,
        settings=settings.catalogue,
        metrics=cast(Metrics, request.app.state.metrics),
    )


Reader = Annotated[CatalogueReader, Depends(get_reader)]
ProductSlug = Annotated[str, Path(max_length=160)]
CollectionSlug = Annotated[str, Path(max_length=120)]


def public_headers(response: Response, reader: CatalogueReader) -> None:
    """Bound browser freshness and stale reuse by the next scheduled change."""
    budget = reader.budget
    age = min(60, budget)
    response.headers["Cache-Control"] = (
        f"public, max-age={age}, stale-while-revalidate={min(120, budget - age)}"
    )
    response.headers["Vary"] = "Accept-Encoding"


@router.get("/categories", status_code=status.HTTP_200_OK)
async def categories(
    reader: Reader, response: Response
) -> tuple[catalogue_schemas.CategoryNode, ...]:
    """List visible category branches with breadcrumbs."""
    result = await reader.categories()
    public_headers(response, reader)
    return result


@router.get("/collections", status_code=status.HTTP_200_OK)
async def collections(
    reader: Reader, response: Response, homepage: bool = False
) -> tuple[catalogue_schemas.CollectionSummary, ...]:
    """List visible collections in editorial or homepage order."""
    result = await reader.collections(homepage)
    public_headers(response, reader)
    return result


@router.get("/collections/{slug}", status_code=status.HTTP_200_OK)
async def collection(
    slug: CollectionSlug, reader: Reader, response: Response
) -> catalogue_schemas.CollectionView:
    """Get collection copy and its ordered visible members."""
    result = await reader.collection(slug)
    public_headers(response, reader)
    return result


@router.get("/products", status_code=status.HTTP_200_OK)
async def products(
    query: Annotated[catalogue_schemas.CatalogueQuery, Query()], reader: Reader, response: Response
) -> catalogue_schemas.CataloguePage[catalogue_schemas.ProductSummary]:
    """List published product cards for the validated filter set."""
    result = await reader.products(query)
    public_headers(response, reader)
    return result


@router.get(
    "/products/{slug}",
    name="catalogue_product",
    response_model=catalogue_schemas.ProductDetail,
    status_code=status.HTTP_200_OK,
    responses={status.HTTP_308_PERMANENT_REDIRECT: {"description": "Historical product slug"}},
)
async def product(
    slug: ProductSlug, request: Request, reader: Reader, response: Response
) -> catalogue_schemas.ProductDetail | RedirectResponse:
    """Return public detail or redirect a visible historical slug."""
    result = await reader.product(slug)
    if isinstance(result, catalogue_schemas.CanonicalProduct):
        redirect = RedirectResponse(
            request.url_for("catalogue_product", slug=result.slug).path,
            status_code=status.HTTP_308_PERMANENT_REDIRECT,
        )
        public_headers(redirect, reader)
        return redirect
    public_headers(response, reader)
    return result
