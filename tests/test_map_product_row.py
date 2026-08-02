"""NEW tests for the ported mapProductRow (mappers.ts)."""

from __future__ import annotations

from app.domain.entities import BusinessType, Product
from app.repositories.mappers import map_product_row


def _row(**overrides):
    base = {
        "id": 1,
        "client_id": "client-1",
        "name": "Blue Shoe",
        "category": "Footwear",
        "product_type": "CLOTHING",
        "search_keywords": "sneaker",
        "description": "A shoe",
        "price": 49.9,
        "status": "AVAILABLE",
        "image_urls": ["https://x/1.jpg"],
        "metadata": {"color": "blue"},
        "created_at": "2026-01-01T00:00:00.000Z",
        "updated_at": "2026-01-02T00:00:00.000Z",
    }
    base.update(overrides)
    return base


def test_full_row_maps_all_fields():
    product = map_product_row(_row())
    assert product == Product(
        id="1",
        client_id="client-1",
        name="Blue Shoe",
        category="Footwear",
        product_type=BusinessType.CLOTHING,
        search_keywords="sneaker",
        description="A shoe",
        price=49.9,
        status="AVAILABLE",
        image_urls=["https://x/1.jpg"],
        metadata={"color": "blue"},
        created_at="2026-01-01T00:00:00.000Z",
        updated_at="2026-01-02T00:00:00.000Z",
    )


def test_id_coerced_to_string():
    assert map_product_row(_row(id=42)).id == "42"


def test_null_product_type_defaults_to_other():
    assert map_product_row(_row(product_type=None)).product_type is BusinessType.OTHER


def test_unknown_product_type_kept_as_raw_string():
    # bare-cast passthrough — an unrecognized enum value survives.
    assert map_product_row(_row(product_type="LEGACY_TYPE")).product_type == "LEGACY_TYPE"


def test_null_category_and_description_become_none():
    product = map_product_row(_row(category=None, description=None))
    assert product.category is None
    assert product.description is None


def test_null_search_keywords_stays_none():
    assert map_product_row(_row(search_keywords=None)).search_keywords is None


def test_null_price_none_and_numeric_coerced():
    assert map_product_row(_row(price=None)).price is None
    assert map_product_row(_row(price=10)).price == 10.0
    # Number("12.5") in TS; float("12.5") here.
    assert map_product_row(_row(price="12.5")).price == 12.5


def test_null_status_becomes_none():
    assert map_product_row(_row(status=None)).status is None


def test_null_image_urls_defaults_to_empty_list():
    assert map_product_row(_row(image_urls=None)).image_urls == []


def test_null_metadata_becomes_none():
    assert map_product_row(_row(metadata=None)).metadata is None


def test_falsy_timestamps_become_none():
    product = map_product_row(_row(created_at=None, updated_at=""))
    assert product.created_at is None
    assert product.updated_at is None
