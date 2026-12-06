"""Owner-notification channel abstraction.

A notifier is resolved **per client**: `get_notifier(client)` reads the
client's `notifier_type` / `notifier_config` DB columns and returns the right
subclass, already loaded with that client's params. Adding a client or
switching one from Telegram to WhatsApp is a DB row change — no code change.

Shared secrets (the Telegram bot token) come from app-level `Settings`, never
from a per-client row; the client row carries only routing params (chat id).

Implementations must:
  - RAISE when their own config is incomplete (missing token or chat id). A
    concrete notifier only gets built because the client's `notifier_type`
    named it, so incomplete config is a misconfiguration, not a preference —
    and a silent no-op there means the owner quietly stops receiving lead
    alerts with nothing in the logs to say why;
  - raise on a genuine delivery failure.
A client that genuinely wants no notifications leaves `notifier_type` unset and
gets a `NullNotifier`, which is the one legitimately silent path. All raises are
isolated by `OwnerNotificationService`, so none can propagate into the webhook
pipeline — they surface as logged errors.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class NotifierBase(ABC):
    @abstractmethod
    def send(self, message: str, **kwargs: Any) -> None:
        """Deliver `message` to this client's owner.

        `kwargs` carries optional context (`subject`, `lead_id`, ...) that
        richer channels may use and simpler ones ignore, so a new notifier can
        be dropped in without touching any calling code.
        """


class NullNotifier(NotifierBase):
    """No-op notifier for clients with no `notifier_type` set (or an unknown
    one). Lets calling code stay branch-free: `get_notifier(client)` always
    returns something `.send()`-able."""

    def send(self, message: str, **kwargs: Any) -> None:
        return None
