"""Rows for the mail tracker's tests."""

import datetime
from typing import Any

from lifetracker.mailtracker.models import MailAccount, MailMessage

WHEN = datetime.datetime(2026, 12, 1, 9, 30, tzinfo=datetime.UTC)


def make_message(account: MailAccount, provider_message_id: str, **fields: Any) -> MailMessage:
    defaults: dict[str, Any] = {"received_at": WHEN, "last_synced": WHEN}
    return MailMessage.objects.create(account=account, provider_message_id=provider_message_id, **(defaults | fields))
