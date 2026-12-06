"""NEW tests (source had no coverage) for the ported LeadQualificationFSM.

Verifies each branch, its precedence, the exact directive strings (with the
Unicode em dash / right-single-quote from the source), and that
`__intentConfirmed` is written into the returned leadData when intent fires.
"""

from __future__ import annotations

from app.domain.entities import ClientLeadField, ConversationState
from app.lib.lead_field_utils import INTENT_CONFIRMED_KEY
from app.services.lead_qualification_fsm import FSMResult, LeadQualificationFSM


def make_field(field_key: str, label: str, *, is_required: bool = True) -> ClientLeadField:
    return ClientLeadField(
        id=f"id-{field_key}",
        client_id="client-1",
        field_key=field_key,
        label=label,
        field_type="text",
        is_required=is_required,
        sort_order=0,
        created_at="2026-01-01T00:00:00.000Z",
    )


fsm = LeadQualificationFSM()


def test_new_no_intent_no_product_goes_browsing():
    result = fsm.evaluate(
        current_state=ConversationState.NEW,
        customer_message="hi, just looking around",
        existing_data={},
        required_lead_fields=[make_field("phone", "Phone")],
    )
    assert result == FSMResult(
        next_state=ConversationState.BROWSING,
        lead_data={},
        handoff_ready=False,
    )
    # No directive in this branch.
    assert result.assistant_directive is None


def test_intent_with_one_missing_field_singular_directive():
    result = fsm.evaluate(
        current_state=ConversationState.NEW,
        customer_message="I want to buy this",
        existing_data={},
        required_lead_fields=[make_field("phone", "Phone Number")],
    )
    assert result.next_state == ConversationState.COLLECTING_INFORMATION
    assert result.handoff_ready is False
    # label lowercased, singular phrasing, em dash.
    assert result.assistant_directive == "Thanks — I still need your phone number."
    assert result.lead_data[INTENT_CONFIRMED_KEY] is True


def test_intent_with_multiple_missing_fields_list_directive():
    result = fsm.evaluate(
        current_state=ConversationState.NEW,
        customer_message="bghit nchri",
        existing_data={},
        required_lead_fields=[
            make_field("phone", "Phone"),
            make_field("address", "Address"),
        ],
    )
    assert result.next_state == ConversationState.COLLECTING_INFORMATION
    # labels joined verbatim (NOT lowercased in the multi-field branch).
    assert result.assistant_directive == "Thanks — I still need: Phone, Address."


def test_intent_with_no_missing_fields_ready_for_handoff():
    result = fsm.evaluate(
        current_state=ConversationState.COLLECTING_INFORMATION,
        customer_message="I want to buy this",
        existing_data={"phone": "0600"},
        required_lead_fields=[make_field("phone", "Phone")],
    )
    assert result.next_state == ConversationState.READY_FOR_HANDOFF
    assert result.handoff_ready is True
    assert result.assistant_directive == (
        "Thanks for the details. I’ve shared this with the business "
        "owner, and they’ll contact you shortly to finalize everything."
    )
    assert result.lead_data[INTENT_CONFIRMED_KEY] is True


def test_intent_persisted_from_existing_data_without_new_match():
    # No regex hit in the message, but __intentConfirmed already set -> hasIntent true.
    result = fsm.evaluate(
        current_state=ConversationState.COLLECTING_INFORMATION,
        customer_message="my phone is 0600",
        existing_data={INTENT_CONFIRMED_KEY: True},
        required_lead_fields=[make_field("phone", "Phone")],
    )
    assert result.next_state == ConversationState.COLLECTING_INFORMATION
    assert result.assistant_directive == "Thanks — I still need your phone."


def test_default_branch_keeps_current_state():
    # No intent, not the NEW-browsing case (state is BROWSING) -> falls through.
    result = fsm.evaluate(
        current_state=ConversationState.BROWSING,
        customer_message="just checking colors",
        existing_data={},
        required_lead_fields=[make_field("phone", "Phone")],
    )
    assert result.next_state == ConversationState.BROWSING
    assert result.handoff_ready is False
    assert result.assistant_directive is None


def test_new_with_product_but_no_intent_skips_browsing():
    # hasProduct is true -> branch 1 guard (!hasProduct) fails -> default branch,
    # state stays NEW.
    result = fsm.evaluate(
        current_state=ConversationState.NEW,
        customer_message="the blue one please",
        existing_data={"product_choice": "Blue Shoe"},
        required_lead_fields=[make_field("product_choice", "Product Choice")],
    )
    assert result.next_state == ConversationState.NEW
    assert result.handoff_ready is False
    assert result.assistant_directive is None


def test_existing_data_is_not_mutated():
    existing = {"phone": "0600"}
    fsm.evaluate(
        current_state=ConversationState.NEW,
        customer_message="I want to buy",
        existing_data=existing,
        required_lead_fields=[make_field("phone", "Phone")],
    )
    # The FSM copies existing_data before setting __intentConfirmed.
    assert existing == {"phone": "0600"}


def test_intent_only_field_optional_ready_for_handoff():
    # No required fields at all -> missing list empty -> handoff on intent.
    result = fsm.evaluate(
        current_state=ConversationState.BROWSING,
        customer_message="I want to order",
        existing_data={},
        required_lead_fields=[make_field("notes", "Notes", is_required=False)],
    )
    assert result.next_state == ConversationState.READY_FOR_HANDOFF
    assert result.handoff_ready is True
