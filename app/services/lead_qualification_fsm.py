"""Port of services/lead-qualification-fsm.ts.

A small state machine that, given the current conversation state, the latest
customer message, the lead data collected so far, and the client's configured
lead fields, decides the next conversation state, whether the lead is ready for
handoff, and an optional directive for the assistant.

Faithful port — same branches, same precedence, same literal directive strings
(including the Unicode em dash `—` U+2014 and right single quote `’` U+2019 from
the source). The `assistant_directive` field is absent (None) in the two
branches where the TS omits it.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.entities import ClientLeadField, ConversationState, LeadData
from app.lib.lead_field_utils import (
    INTENT_CONFIRMED_KEY,
    PURCHASE_INTENT_REGEX,
    find_likely_product_lead_field,
    has_lead_value,
    read_lead_value,
)


@dataclass(frozen=True)
class FSMResult:
    """Port of the object literal the TS `evaluate` returns."""

    next_state: ConversationState
    lead_data: LeadData
    handoff_ready: bool
    assistant_directive: str | None = None


class LeadQualificationFSM:
    def evaluate(
        self,
        *,
        current_state: ConversationState,
        customer_message: str,
        existing_data: LeadData,
        required_lead_fields: list[ClientLeadField],
    ) -> FSMResult:
        # TS: `const leadData = { ...input.existingData }` — shallow copy.
        lead_data: LeadData = dict(existing_data)
        has_intent = bool(PURCHASE_INTENT_REGEX.search(customer_message)) or bool(
            # Reads INTENT from the ORIGINAL existing_data (not the copy), like TS.
            read_lead_value(existing_data, INTENT_CONFIRMED_KEY)
        )
        if has_intent:
            lead_data[INTENT_CONFIRMED_KEY] = True
        product_field = find_likely_product_lead_field(required_lead_fields)
        has_product = (
            has_lead_value(lead_data, product_field.field_key)
            if product_field
            else False
        )
        missing_required_fields = [
            field
            for field in required_lead_fields
            if field.is_required and not has_lead_value(lead_data, field.field_key)
        ]

        if (
            current_state == ConversationState.NEW
            and not has_intent
            and not has_product
        ):
            return FSMResult(
                next_state=ConversationState.BROWSING,
                lead_data=lead_data,
                handoff_ready=False,
            )

        if has_intent and len(missing_required_fields) > 0:
            if len(missing_required_fields) == 1:
                assistant_directive = (
                    f"Thanks — I still need your "
                    f"{missing_required_fields[0].label.lower()}."
                )
            else:
                labels = ", ".join(field.label for field in missing_required_fields)
                assistant_directive = f"Thanks — I still need: {labels}."
            return FSMResult(
                next_state=ConversationState.COLLECTING_INFORMATION,
                lead_data=lead_data,
                handoff_ready=False,
                assistant_directive=assistant_directive,
            )

        if has_intent and len(missing_required_fields) == 0:
            return FSMResult(
                next_state=ConversationState.READY_FOR_HANDOFF,
                lead_data=lead_data,
                handoff_ready=True,
                assistant_directive=(
                    "Thanks for the details. I’ve shared this with the business "
                    "owner, and they’ll contact you shortly to finalize everything."
                ),
            )

        return FSMResult(
            next_state=current_state,
            lead_data=lead_data,
            handoff_ready=False,
        )
