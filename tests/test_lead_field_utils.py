"""NEW tests (source had no coverage) for the ported lib/lead-field-utils.ts.

These verify the ported Python behaves like the TS source. The intent-regex
cases were cross-checked against the actual JS `RegExp` for boolean parity.
"""

from __future__ import annotations

import pytest

from app.domain.entities import ClientLeadField
from app.lib.lead_field_utils import (
    PURCHASE_INTENT_REGEX,
    find_likely_product_lead_field,
    has_lead_value,
    normalize_field_key,
    read_lead_value,
)


def make_field(
    *,
    field_key: str,
    label: str,
    is_required: bool = False,
    field_type: str = "text",
    sort_order: int = 0,
) -> ClientLeadField:
    return ClientLeadField(
        id=f"id-{field_key}",
        client_id="client-1",
        field_key=field_key,
        label=label,
        field_type=field_type,
        is_required=is_required,
        sort_order=sort_order,
        created_at="2026-01-01T00:00:00.000Z",
    )


# --- read_lead_value -------------------------------------------------------


def test_read_lead_value_exact_key_wins():
    assert read_lead_value({"phone": "0600"}, "phone") == "0600"


def test_read_lead_value_snake_to_camel_fallback():
    # key absent as-is; found under its snake->camel form.
    assert read_lead_value({"productName": "Shoe"}, "product_name") == "Shoe"


def test_read_lead_value_exact_key_preferred_over_camel():
    data = {"product_name": "snake", "productName": "camel"}
    assert read_lead_value(data, "product_name") == "snake"


def test_read_lead_value_absent_returns_none():
    assert read_lead_value({}, "phone") is None


def test_read_lead_value_present_null_is_returned():
    # TS checks `!== undefined`, so a present null value is returned (not skipped).
    assert read_lead_value({"phone": None}, "phone") is None


def test_read_lead_value_camel_conversion_only_lowercase_after_underscore():
    # regex is `_([a-z])`; `_1` is not converted.
    assert read_lead_value({"field_1": "x"}, "field_1") == "x"


# --- has_lead_value --------------------------------------------------------


def test_has_lead_value_nonblank_string_true():
    assert has_lead_value({"name": "Sam"}, "name") is True


def test_has_lead_value_blank_string_false():
    assert has_lead_value({"name": "   "}, "name") is False


def test_has_lead_value_empty_string_false():
    assert has_lead_value({"name": ""}, "name") is False


def test_has_lead_value_absent_false():
    assert has_lead_value({}, "name") is False


def test_has_lead_value_present_null_false():
    assert has_lead_value({"name": None}, "name") is False


@pytest.mark.parametrize("value", [0, False, 1, True, 3.5, ["x"], {"k": "v"}])
def test_has_lead_value_non_string_nonnull_true(value):
    # Any non-null, non-string value counts (incl. 0 and False — `!== null && !== undefined`).
    assert has_lead_value({"f": value}, "f") is True


def test_has_lead_value_uses_camel_fallback():
    assert has_lead_value({"productName": "Shoe"}, "product_name") is True


# --- normalize_field_key ---------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("productName", "product_name"),
        ("ProductName", "product_name"),
        ("phone", "phone"),
        ("product_name", "product_name"),
        ("field1Value", "field1_value"),
        ("ABC", "abc"),  # no lower/digit-before-upper boundary -> just lowercased
    ],
)
def test_normalize_field_key(value, expected):
    assert normalize_field_key(value) == expected


# --- find_likely_product_lead_field (the flagged HEURISTIC) ----------------


def test_find_product_field_matches_on_key_token():
    fields = [
        make_field(field_key="name", label="Name"),
        make_field(field_key="product_choice", label="Choice"),
    ]
    assert find_likely_product_lead_field(fields).field_key == "product_choice"


def test_find_product_field_matches_on_label_token_with_spaces():
    # key has no token; label "Preferred Model" -> normalized "preferred_model".
    fields = [make_field(field_key="pref", label="Preferred Model")]
    assert find_likely_product_lead_field(fields).field_key == "pref"


@pytest.mark.parametrize(
    "token_key",
    ["product", "item", "service", "model", "listing", "package"],
)
def test_find_product_field_all_tokens(token_key):
    fields = [make_field(field_key=f"my_{token_key}_x", label="X")]
    assert find_likely_product_lead_field(fields) is not None


def test_find_product_field_returns_first_match():
    fields = [
        make_field(field_key="product_a", label="A"),
        make_field(field_key="item_b", label="B"),
    ]
    assert find_likely_product_lead_field(fields).field_key == "product_a"


def test_find_product_field_none_when_no_match():
    fields = [
        make_field(field_key="name", label="Name"),
        make_field(field_key="phone", label="Phone"),
    ]
    assert find_likely_product_lead_field(fields) is None


def test_find_product_field_empty_list_none():
    assert find_likely_product_lead_field([]) is None


def test_find_product_field_camelcase_key_normalized():
    # productModel -> normalized "product_model" contains "product".
    fields = [make_field(field_key="productModel", label="X")]
    assert find_likely_product_lead_field(fields).field_key == "productModel"


# --- PURCHASE_INTENT_REGEX (booleans cross-checked vs JS) ------------------


@pytest.mark.parametrize(
    "message",
    [
        "I want to buy this",
        "can I purchase it",
        "quel est le prix?",
        "combien ça coûte",
        "je veux acheter",
        "acheté hier",
        "bghit nchri",
        "chhal hada",
        "شحال هذا؟",
        "بغيت نشري",
        "BUY NOW",
    ],
)
def test_intent_regex_positive(message):
    assert PURCHASE_INTENT_REGEX.search(message) is not None


@pytest.mark.parametrize(
    "message",
    [
        "just looking thanks",
        "hello how are you",
        "merci beaucoup",
        "salam labas",
        "",
    ],
)
def test_intent_regex_negative(message):
    assert PURCHASE_INTENT_REGEX.search(message) is None
