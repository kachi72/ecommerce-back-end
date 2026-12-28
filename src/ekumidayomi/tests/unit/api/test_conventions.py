"""Tests for reusable API query and response conventions."""

import ast
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated
from uuid import UUID

import pytest
from fastapi import Depends, FastAPI
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, TypeAdapter, ValidationError

from ekumidayomi.api.errors import register_error_handlers
from ekumidayomi.api.query import SortField, pagination, parse_filters, parse_sort
from ekumidayomi.api.schemas import (
    APIEntityId,
    MoneyResponse,
    Page,
    PageMeta,
    UTCDateTime,
    serialize_page,
)
from ekumidayomi.auth.rate_dependencies import identify_rate_limit
from ekumidayomi.core.application import create_app
from ekumidayomi.core.settings import Settings
from ekumidayomi.core.types import Money, PageRequest
from ekumidayomi.core.types import Page as DomainPage
from ekumidayomi.users.rate_dependencies import profile_rate_limit


def test_api_layer_does_not_own_transaction_commits() -> None:
    """Keep transaction ownership in application use cases, not HTTP adapters."""

    project_root = Path(__file__).resolve().parents[5]
    api_root = project_root / "src" / "ekumidayomi" / "api"
    violations: list[str] = []
    for path in api_root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "commit"
            ):
                violations.append(f"{path.relative_to(project_root)}:{node.lineno}")

    assert violations == [], (
        f"API transaction commits belong in application use cases: {violations}"
    )


def test_pagination_is_bounded() -> None:
    assert pagination(page=2, page_size=50).offset == 50

    with pytest.raises(ValueError, match="page must be at least 1"):
        pagination(page=0, page_size=20)
    with pytest.raises(ValueError, match="page_size must be between"):
        pagination(page=1, page_size=101)


@pytest.mark.asyncio
async def test_pagination_query_validation_uses_the_stable_error_envelope() -> None:
    application = FastAPI()
    register_error_handlers(application)

    @application.get("/items")
    async def items(page_request: Annotated[PageRequest, Depends(pagination)]) -> dict[str, int]:
        return page_request.to_dict()

    async with AsyncClient(
        transport=ASGITransport(app=application),
        base_url="http://test",
    ) as client:
        valid_response = await client.get("/items?page=2&page_size=50")
        invalid_response = await client.get(
            "/items?page=password-not-for-response&page_size=101",
            headers={"X-Request-ID": "pagination-validation"},
        )

    assert valid_response.json() == {"page": 2, "page_size": 50}
    assert invalid_response.status_code == 422
    assert invalid_response.json()["error"] == {
        "code": "request_validation_failed",
        "message": "Request validation failed",
        "details": {
            "fields": [
                {
                    "path": "query.page",
                    "code": "invalid_type",
                    "message": "Value has an invalid type",
                },
                {
                    "path": "query.page_size",
                    "code": "out_of_range",
                    "message": "Value is outside the allowed range",
                },
            ]
        },
        "request_id": "pagination-validation",
    }
    assert "password-not-for-response" not in invalid_response.text


def test_empty_page_uses_stable_metadata() -> None:
    page = Page[int](
        items=[],
        pagination=PageMeta(
            page=1,
            page_size=20,
            total_items=0,
            total_pages=0,
            has_previous=False,
            has_next=False,
        ),
    )

    assert page.model_dump() == {
        "items": [],
        "pagination": {
            "page": 1,
            "page_size": 20,
            "total_items": 0,
            "total_pages": 0,
            "has_previous": False,
            "has_next": False,
        },
    }


def test_page_rejects_inconsistent_metadata_and_item_counts() -> None:
    with pytest.raises(ValidationError, match="total_pages does not match"):
        PageMeta(
            page=1,
            page_size=20,
            total_items=21,
            total_pages=1,
            has_previous=False,
            has_next=False,
        )

    metadata = PageMeta(
        page=1,
        page_size=1,
        total_items=2,
        total_pages=2,
        has_previous=False,
        has_next=True,
    )
    with pytest.raises(ValidationError, match="items cannot exceed page_size"):
        Page[int](items=[1, 2], pagination=metadata)


def test_domain_page_serialization_preserves_metadata() -> None:
    domain_page = DomainPage(items=(1, 2), total_items=3, page=1, page_size=2)

    assert Page[int].from_domain(domain_page) == serialize_page(domain_page)
    assert serialize_page(domain_page, items=(10, 20)).items == [10, 20]
    assert serialize_page(domain_page).pagination.has_next is True


def test_money_response_uses_a_four_place_decimal_string() -> None:
    response = MoneyResponse.from_domain(Money.from_value(amount="1500", currency="ngn"))

    assert response.model_dump() == {"amount": "1500.0000", "currency": "NGN"}
    assert response.model_dump_json() == '{"amount":"1500.0000","currency":"NGN"}'


@pytest.mark.parametrize(
    "amount",
    ["1500", "1500.0", "1500.001", "1500.00000", "01.0000", "1." + "\u0660" * 4, "10.0000\n"],
)
def test_money_response_rejects_noncanonical_amounts(amount: str) -> None:
    with pytest.raises(ValidationError):
        MoneyResponse(amount=amount)


@pytest.mark.parametrize("currency", ["ngn", "NG", "NGNN", "N1N"])
def test_money_response_rejects_noncanonical_currency_codes(currency: str) -> None:
    with pytest.raises(ValidationError):
        MoneyResponse(amount="1500.0000", currency=currency)


@pytest.mark.parametrize("amount", [1500, 1500.0, Decimal("1500"), True])
def test_money_response_rejects_non_string_amounts(amount: object) -> None:
    with pytest.raises(ValidationError):
        MoneyResponse.model_validate({"amount": amount, "currency": "NGN"})


@pytest.mark.parametrize("amount", ["NaN", "Infinity", "-Infinity", "1000000000000000.0000"])
def test_money_response_rejects_nonfinite_or_out_of_precision_amounts(amount: str) -> None:
    with pytest.raises(ValidationError):
        MoneyResponse(amount=amount)


@pytest.mark.parametrize("amount", ["999999999999999.9999", "-999999999999999.9999"])
def test_money_response_accepts_signed_precision_boundaries(amount: str) -> None:
    value = Money.from_value(amount=amount, currency=" usd ")
    assert MoneyResponse.from_domain(value).model_dump() == {"amount": amount, "currency": "USD"}


async def test_money_is_a_string_in_the_http_response() -> None:
    application = FastAPI()

    @application.get("/money", response_model=MoneyResponse)
    async def money() -> MoneyResponse:
        return MoneyResponse.from_domain(Money.from_value(amount="1500.12345"))

    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.get("/money")

    assert response.status_code == 200
    assert response.json() == {"amount": "1500.1234", "currency": "NGN"}


class SerializationProbe(BaseModel):
    identifier: APIEntityId
    occurred_at: UTCDateTime


def test_identifiers_and_timestamps_serialize_canonically() -> None:
    identifier = UUID("7b9c61d4-81d5-4bf4-8945-3354a481b109")
    value = SerializationProbe(
        identifier=identifier,
        occurred_at=datetime(2026, 8, 31, 13, 30, tzinfo=timezone(timedelta(hours=1))),
    )

    assert value.model_dump(mode="json") == {
        "identifier": str(identifier),
        "occurred_at": "2026-08-31T12:30:00Z",
    }
    with pytest.raises(ValidationError, match="datetime must be timezone-aware"):
        SerializationProbe(identifier=identifier, occurred_at=datetime(2026, 8, 31, 12, 30))


def test_serialization_types_publish_safe_openapi_examples() -> None:
    schema = SerializationProbe.model_json_schema()
    money_schema = TypeAdapter(MoneyResponse).json_schema()

    assert schema["$defs"]["APIEntityId"]["examples"] == ["7b9c61d4-81d5-4bf4-8945-3354a481b109"]
    assert schema["$defs"]["UTCDateTime"]["examples"] == ["2026-08-31T12:30:00Z"]
    assert money_schema["properties"]["amount"]["examples"] == ["1500.0000"]
    assert money_schema["properties"]["amount"]["type"] == "string"
    assert money_schema["properties"]["currency"]["examples"] == ["NGN"]


def test_sorting_is_allowlisted_unique_and_stable() -> None:
    allowed = frozenset({"created_at", "name", "id"})

    assert parse_sort("-created_at,name", allowed=allowed) == (
        SortField("created_at", "desc"),
        SortField("name", "asc"),
        SortField("id", "asc"),
    )
    assert parse_sort("-id", allowed=allowed) == (SortField("id", "desc"),)
    assert parse_sort(None, allowed=allowed) == (SortField("id", "asc"),)

    with pytest.raises(ValueError, match="not allowed"):
        parse_sort("email", allowed=allowed)
    with pytest.raises(ValueError, match="unique"):
        parse_sort("name,-name", allowed=allowed)


@pytest.mark.parametrize(
    "value,allowed,message",
    [
        ("", frozenset({"name"}), "must include id"),
        (",name", frozenset({"name", "id"}), "not allowed"),
        ("name,", frozenset({"name", "id"}), "not allowed"),
        ("-", frozenset({"id"}), "not allowed"),
        ("a" * 501, frozenset({"id"}), "too long"),
        (",".join(f"field_{index}" for index in range(11)), frozenset({"id"}), "at most 10"),
    ],
)
def test_sorting_rejects_malformed_or_unbounded_values(
    value: str,
    allowed: frozenset[str],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        parse_sort(value, allowed=allowed)


def test_filters_are_allowlisted_and_preserve_colons_in_values() -> None:
    allowed = frozenset({"status", "created_at"})

    assert parse_filters(
        ["status:active", "created_at:2026-08-31T12:30:00Z"],
        allowed=allowed,
    ) == {
        "status": "active",
        "created_at": "2026-08-31T12:30:00Z",
    }


@pytest.mark.parametrize(
    "values,allowed,message",
    [
        (["status:active", "status:inactive"], frozenset({"status"}), "unique"),
        (["email:value"], frozenset({"status"}), "unique allowed"),
        (["status"], frozenset({"status"}), "unique allowed"),
        (["status:"], frozenset({"status"}), "unique allowed"),
        (["status: active"], frozenset({"status"}), "unique allowed"),
        (["status:" + "a" * 501], frozenset({"status"}), "too long"),
        ([f"field_{index}:value" for index in range(21)], frozenset({"status"}), "at most 20"),
        (None, frozenset(), "safe field names"),
    ],
)
def test_filters_reject_unknown_duplicate_malformed_or_unbounded_values(
    values: list[str] | None,
    allowed: frozenset[str],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        parse_filters(values, allowed=allowed)


def test_profile_routes_use_the_profile_specific_rate_limit() -> None:
    application = create_app(Settings(_env_file=None, check_dependencies_on_startup=False))
    profile_routes = [
        route
        for route in iter_route_contexts(application.routes)
        if route.path is not None and route.path.startswith("/api/v1/profile")
    ]

    assert profile_routes
    for route in profile_routes:
        calls = {dependency.call for dependency in route.dependant.dependencies}
        assert profile_rate_limit in calls
        assert identify_rate_limit not in calls


def test_admin_catalogue_route_conventions() -> None:
    """Check the registered schema namespace, status constants and versioned mount."""
    from ekumidayomi.api.v1 import admin_catalogue

    application = create_app(Settings(_env_file=None, check_dependencies_on_startup=False))
    paths = application.openapi()["paths"]
    assert "/api/v1/admin/catalogue/products/{product_id}/preview" in paths
    source = Path(admin_catalogue.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert any(
        isinstance(node, ast.ImportFrom)
        and node.module == "ekumidayomi.catalogue"
        and any(
            alias.name == "schemas" and alias.asname == "catalogue_schemas" for alias in node.names
        )
        for node in tree.body
    )
    for fn in (node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)):
        for decorator in fn.decorator_list:
            if isinstance(decorator, ast.Call):
                arg = next(kw.value for kw in decorator.keywords if kw.arg == "status_code")
                assert isinstance(arg, ast.Attribute) and isinstance(arg.value, ast.Name)
                assert arg.value.id == "status" and arg.attr.startswith("HTTP_")
