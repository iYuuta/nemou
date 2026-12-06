"""NEW tests for the ported business-templates (templates verified verbatim
against the source separately; these lock the lookup + default-field logic)."""

from __future__ import annotations

from app.domain.entities import BusinessType
from app.lib.business_templates import (
    TEMPLATES,
    get_business_template,
    get_default_lead_fields,
)


def test_all_26_business_types_have_a_template():
    assert set(TEMPLATES) == {bt.value for bt in BusinessType}


def test_get_business_template_known():
    assert get_business_template(BusinessType.CAR_RENTAL) is TEMPLATES["CAR_RENTAL"]


def test_get_business_template_accepts_raw_string():
    assert get_business_template("HOTEL") is TEMPLATES["HOTEL"]


def test_get_business_template_unknown_falls_back_to_other():
    assert get_business_template("NOT_A_TYPE") is TEMPLATES["OTHER"]


def test_get_default_lead_fields_maps_catalog_entries():
    fields = get_default_lead_fields(BusinessType.CAR_RENTAL)
    # keys come from the template in order; sort_order is the index.
    assert [f.field_key for f in fields] == [
        "fullName",
        "phoneNumber",
        "pickupDate",
        "returnDate",
        "productRequested",
    ]
    assert [f.sort_order for f in fields] == [0, 1, 2, 3, 4]
    pickup = next(f for f in fields if f.field_key == "pickupDate")
    assert pickup.label == "Pickup / appointment date"
    assert pickup.field_type == "date"
    assert pickup.is_required is True
    notes = get_default_lead_fields(BusinessType.CAR_SALES)
    notes_field = next(f for f in notes if f.field_key == "notes")
    assert notes_field.is_required is False  # only optional catalog field
