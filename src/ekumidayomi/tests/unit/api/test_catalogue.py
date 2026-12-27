from unittest.mock import AsyncMock, Mock

from httpx import ASGITransport, AsyncClient

from ekumidayomi.api.v1.catalogue import get_reader
from ekumidayomi.catalogue import schemas
from ekumidayomi.catalogue.errors import ProductNotFoundError
from ekumidayomi.catalogue.read_service import CatalogueReader
from ekumidayomi.core.application import create_app
from ekumidayomi.core.settings import Settings


async def test_public_routes_and_alias(test_settings: Settings) -> None:
    """Mount five anonymous routes and preserve canonical redirects and cache limits."""
    app = create_app(test_settings)
    reader = Mock(spec=CatalogueReader)
    reader.budget = 12
    reader.categories = AsyncMock(return_value=())
    reader.collections = AsyncMock(return_value=())
    reader.product = AsyncMock(return_value=schemas.CanonicalProduct(slug="new"))
    app.dependency_overrides[get_reader] = lambda: reader
    root = "/api/v1/catalogue"
    paths = app.openapi()["paths"]
    assert {p for p in paths if p.startswith(root)} == {
        root + suffix
        for suffix in (
            "/categories",
            "/collections",
            "/collections/{slug}",
            "/products",
            "/products/{slug}",
        )
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        for suffix in ("/categories", "/collections?homepage=true"):
            result = await client.get(root + suffix)
            assert result.status_code == 200 and result.json() == []
            assert result.headers["cache-control"] == "public, max-age=12, stale-while-revalidate=0"
            assert result.headers["vary"] == "Accept-Encoding"
        redirect = await client.get(root + "/products/old", follow_redirects=False)
        assert (
            redirect.status_code == 308 and redirect.headers["location"] == root + "/products/new"
        )
        reader.product.side_effect = ProductNotFoundError()
        assert (await client.get(root + "/products/hidden")).status_code == 404
        assert (await client.get(root + "/products?sort=rating")).status_code == 422
        reader.products = AsyncMock(
            return_value=schemas.CataloguePage[schemas.ProductSummary](
                items=(), page=1, page_size=24, total=0
            )
        )
        assert (await client.get(root + "/products?size=M&size=S")).status_code == 200
        assert reader.products.await_args.args[0].size == ("m", "s")
