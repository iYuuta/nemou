"""NEW tests for the ported gemini-tools builder (full structure verified
verbatim against the source separately; these lock the per-field mapping)."""

from __future__ import annotations

import pytest

from app.domain.entities import ClientLeadField
from app.providers.ai.gemini_tools import build_tools_for_client


def _clf(key: str, field_type: str, label: str = "Label") -> ClientLeadField:
    return ClientLeadField(
        id="i", client_id="c", field_key=key, label=label, field_type=field_type,
        is_required=True, sort_order=0, created_at="t",
    )


def _decls(fields):
    return {d["name"]: d for d in build_tools_for_client(fields)[0]["function_declarations"]}


def test_four_tools_always_present():
    decls = _decls([])
    assert set(decls) == {
        "search_products",
        "list_available_products",
        "save_lead_info",
        "update_conversation_action",
    }


def test_search_products_requires_query():
    decls = _decls([])
    assert decls["search_products"]["parameters"]["required"] == ["query"]
    assert set(decls["search_products"]["parameters"]["properties"]) == {"query", "attributes_json"}


def test_update_action_enum_and_required():
    action = _decls([])["update_conversation_action"]["parameters"]
    assert action["required"] == ["action", "product_ids"]
    assert action["properties"]["action"]["enum"] == [
        "ASK_IMAGES", "SEND_IMAGES", "ESCALATE_TO_HUMAN", "BROWSE_CATALOG", "CONFIRM_ORDER",
    ]
    assert action["properties"]["product_ids"]["type"] == "ARRAY"
    assert action["properties"]["product_ids"]["items"]["type"] == "STRING"


@pytest.mark.parametrize(
    ("field_type", "expected_type"),
    [("number", "NUMBER"), ("boolean", "BOOLEAN"), ("text", "STRING"), ("date", "STRING")],
)
def test_lead_field_type_mapping(field_type, expected_type):
    decls = _decls([_clf("f", field_type)])
    prop = decls["save_lead_info"]["parameters"]["properties"]["f"]
    assert prop["type"] == expected_type


def test_date_field_description_mentions_iso():
    decls = _decls([_clf("when", "date", label="Pickup date")])
    prop = decls["save_lead_info"]["parameters"]["properties"]["when"]
    assert prop["description"] == (
        "Customer's Pickup date. Use an ISO-like date string such as YYYY-MM-DD when possible."
    )


def test_non_date_field_description():
    decls = _decls([_clf("name", "text", label="Full name")])
    prop = decls["save_lead_info"]["parameters"]["properties"]["name"]
    assert prop["description"] == "Customer's Full name."


def test_save_lead_info_properties_keyed_by_field_key():
    decls = _decls([_clf("phoneNumber", "text"), _clf("age", "number")])
    props = decls["save_lead_info"]["parameters"]["properties"]
    assert set(props) == {"phoneNumber", "age"}
