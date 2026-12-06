"""Port of providers/ai/gemini-tools.ts.

Builds the Gemini function-declaration tool set for a client, keyed off the
client's configurable lead fields.

SDK-FORK FLAG: the TS builds these with `@google/generative-ai`'s `SchemaType`
enum + camelCase `functionDeclarations`. This project uses the `google-genai`
Python SDK instead, whose schema shape is snake_case `function_declarations` and
uppercase `Type` names ("OBJECT"/"STRING"/"NUMBER"/"BOOLEAN"/"ARRAY"). So the
STRUCTURE here is adapted to google-genai (a necessary, non-behavioral change
because the SDK changed); the SEMANTIC content — every tool name, every
description string, the enum values, the `required` lists, and the lead-field
type mapping — is identical to the source. The declarations are plain dicts
(google-genai coerces dict tool declarations), keeping this a pure, testable
function; the provider passes them through opaquely (per the AIProvider port).
"""

from __future__ import annotations

from typing import Any

from app.domain.entities import ClientLeadField


def build_tools_for_client(client_lead_fields: list[ClientLeadField]) -> list[dict[str, Any]]:
    save_lead_info_properties = {
        field.field_key: _build_lead_field_schema(field) for field in client_lead_fields
    }

    return [
        {
            "function_declarations": [
                {
                    "name": "search_products",
                    "description": (
                        "Search the product catalog whenever the customer names or "
                        "implies a specific product, item, category, or type — in any "
                        "language (e.g. 'jacket', 'blue t-shirt', 'jeans', '7wayej dyal "
                        "chta'). Call this DIRECTLY; do not call list_available_products "
                        "first to check what exists — search_products already searches "
                        "everything."
                    ),
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "query": {
                                "type": "STRING",
                                "description": "Short product search query based on the customer's request.",
                            },
                            "attributes_json": {
                                "type": "STRING",
                                "description": (
                                    "Optional. A JSON object string of specific attribute "
                                    'filters the customer wants, e.g. {"size":"M","color":"blue"}. '
                                    "Only include attributes the customer actually specified. "
                                    "Omit if none."
                                ),
                            },
                        },
                        "required": ["query"],
                    },
                },
                {
                    "name": "list_available_products",
                    "description": (
                        "List every product name, for fully open-ended browsing only — "
                        "the customer named no product, item, or category at all (e.g. "
                        "'what do you sell', 'شنو كاين عندكم', 'show me your catalog'). If "
                        "the customer names or implies any specific product/item/category "
                        "(even broad, like 'jackets' or 'shoes'), call search_products "
                        "instead, not this."
                    ),
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {},
                    },
                },
                {
                    "name": "save_lead_info",
                    "description": (
                        "Save any lead or qualification details the customer provides. "
                        "Use this incrementally whenever new information is shared."
                    ),
                    "parameters": {
                        "type": "OBJECT",
                        "properties": save_lead_info_properties,
                    },
                },
                {
                    "name": "update_conversation_action",
                    "description": (
                        "Update the conversation action when you want to ask for images, "
                        "send images, escalate to a human, or mark the conversation as "
                        "browsing the catalog."
                    ),
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "action": {
                                "type": "STRING",
                                "format": "enum",
                                "description": (
                                    "Conversation action to update. Call CONFIRM_ORDER "
                                    "before telling the customer their order/booking is "
                                    "confirmed — it will tell you if anything is still "
                                    "missing."
                                ),
                                "enum": [
                                    "ASK_IMAGES",
                                    "SEND_IMAGES",
                                    "ESCALATE_TO_HUMAN",
                                    "BROWSE_CATALOG",
                                    "CONFIRM_ORDER",
                                ],
                            },
                            "product_ids": {
                                "type": "ARRAY",
                                "description": (
                                    "Relevant product UUIDs for image-related actions. "
                                    "Leave empty for actions that do not target products."
                                ),
                                "items": {
                                    "type": "STRING",
                                    "description": "Product UUID.",
                                },
                            },
                        },
                        "required": ["action", "product_ids"],
                    },
                },
            ]
        }
    ]


def _build_lead_field_schema(field: ClientLeadField) -> dict[str, Any]:
    description = (
        f"Customer's {field.label}. Use an ISO-like date string such as YYYY-MM-DD when possible."
        if field.field_type == "date"
        else f"Customer's {field.label}."
    )

    # TS switch: number -> NUMBER, boolean -> BOOLEAN, date/text/default -> STRING.
    if field.field_type == "number":
        return {"type": "NUMBER", "description": description}
    if field.field_type == "boolean":
        return {"type": "BOOLEAN", "description": description}
    return {"type": "STRING", "description": description}
