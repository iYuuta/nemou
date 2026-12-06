"""Tests for the human-readable owner-notification formatter (NEW — the TS
source sent a raw JSON dump). The point of this module is that the output is
driven by each client's OWN configured lead fields and business type, so the
cases below deliberately use several different business templates."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.domain.entities import BusinessType
from app.lib.lead_notification_format import (
    format_lead_notification,
    format_lead_notification_body,
    lead_event_headline,
)


def field(key, label, sort_order):
    return SimpleNamespace(field_key=key, label=label, sort_order=sort_order)


# --- headline is per business template --------------------------------------


@pytest.mark.parametrize(
    "business_type,expected",
    [
        (BusinessType.CLOTHING, "New lead"),
        (BusinessType.ECOMMERCE, "New lead"),
        (BusinessType.CAR_SALES, "New lead"),
        (BusinessType.RESTAURANT, "New reservation request"),
        (BusinessType.CAFE, "New reservation request"),
        (BusinessType.HOTEL, "New reservation request"),
        (BusinessType.CAR_RENTAL, "New reservation request"),
        (BusinessType.TRAVEL_AGENCY, "New reservation request"),
        (BusinessType.DENTAL_CLINIC, "New appointment request"),
        (BusinessType.SALON, "New appointment request"),
        (BusinessType.SPA, "New appointment request"),
        (BusinessType.AUTO_REPAIR, "New appointment request"),
        (BusinessType.APPOINTMENT_BASED, "New appointment request"),
    ],
)
def test_headline_varies_by_business_type(business_type, expected):
    assert lead_event_headline(business_type, escalated=False) == expected


def test_escalation_headline_outranks_business_type():
    assert (
        lead_event_headline(BusinessType.RESTAURANT, escalated=True)
        == "Human handoff requested"
    )


def test_unknown_business_type_falls_back_to_new_lead():
    # A legacy/unrecognised value in the DB must not break the notification.
    assert lead_event_headline("SOMETHING_NEW", escalated=False) == "New lead"


def test_headline_accepts_the_raw_string_form():
    assert lead_event_headline("HOTEL", escalated=False) == "New reservation request"


# --- body is per client's configured fields ---------------------------------


def test_body_is_labelled_lines_in_sort_order_not_json():
    fields = [
        field("productRequested", "Product requested", 2),
        field("fullName", "Full name", 0),
        field("phoneNumber", "Phone number", 1),
    ]
    body = format_lead_notification_body(
        {"fullName": "Sara", "phoneNumber": "0600000000", "productRequested": "Hoodie noir"},
        fields,
    )

    assert body == (
        "Full name: Sara\nPhone number: 0600000000\nProduct requested: Hoodie noir"
    )
    assert "{" not in body and '"' not in body


def test_hotel_fields_render_with_their_own_labels():
    """Same formatter, different template — no clothing-specific wording."""
    fields = [
        field("fullName", "Full name", 0),
        field("phoneNumber", "Phone number", 1),
        field("pickupDate", "Check-in", 2),
        field("returnDate", "Check-out", 3),
    ]
    body = format_lead_notification_body(
        {"fullName": "Ali", "phoneNumber": "0611", "pickupDate": "2026-09-01", "returnDate": "2026-09-04"},
        fields,
    )

    assert body == "Full name: Ali\nPhone number: 0611\nCheck-in: 2026-09-01\nCheck-out: 2026-09-04"


def test_empty_and_missing_values_are_omitted_not_blank_lines():
    fields = [
        field("fullName", "Full name", 0),
        field("phoneNumber", "Phone number", 1),
        field("notes", "Notes", 2),
    ]
    body = format_lead_notification_body({"fullName": "Sara", "notes": "   "}, fields)

    assert body == "Full name: Sara"


def test_value_with_no_configured_field_is_still_shown():
    """Dropping captured customer data from the owner's alert is worse than an
    imperfect label."""
    body = format_lead_notification_body(
        {"fullName": "Sara", "partySize": 4}, [field("fullName", "Full name", 0)]
    )

    assert body == "Full name: Sara\nParty size: 4"


def test_numbers_booleans_and_lists_render_readably():
    fields = [
        field("partySize", "Party size", 0),
        field("hasParking", "Needs parking", 1),
        field("sizes", "Sizes", 2),
    ]
    body = format_lead_notification_body(
        {"partySize": 4.0, "hasParking": True, "sizes": ["M", "L"]}, fields
    )

    assert body == "Party size: 4\nNeeds parking: Yes\nSizes: M, L"


def test_no_values_at_all_still_produces_a_useful_message():
    body = format_lead_notification_body({}, [field("fullName", "Full name", 0)])
    assert body == "A lead was captured but no field values were recorded."


# --- full subject + body ----------------------------------------------------


def test_format_lead_notification_reads_end_to_end():
    subject, body = format_lead_notification(
        business_name="Atlas",
        business_type=BusinessType.CLOTHING,
        lead_data={"fullName": "Sara", "phoneNumber": "0600000000"},
        client_lead_fields=[field("fullName", "Full name", 0), field("phoneNumber", "Phone number", 1)],
        escalated=False,
    )

    # OwnerNotificationService renders the Telegram text as subject + "\n\n" + body.
    assert f"{subject}\n\n{body}" == (
        "New lead: Atlas\n\nFull name: Sara\nPhone number: 0600000000"
    )


def test_escalated_notification_says_a_human_was_asked_for():
    subject, body = format_lead_notification(
        business_name="Atlas",
        business_type=BusinessType.RESTAURANT,
        lead_data={"fullName": "Sara"},
        client_lead_fields=[field("fullName", "Full name", 0)],
        escalated=True,
    )

    assert subject == "Human handoff requested: Atlas"
    assert body == "The customer asked to speak to a human.\n\nFull name: Sara"
