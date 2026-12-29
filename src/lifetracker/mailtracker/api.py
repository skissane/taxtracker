"""The REST API's mail tracker endpoints. Read-only."""

import datetime

from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from ninja import Query, Router, Schema

from lifetracker.api.pagination import Page, PageParams
from lifetracker.mailtracker.models import GmailConnection, MailAccount, MailAttachment, MailLabel, MailMessage

router = Router(tags=["mailtracker"])


class MailAccountOut(Schema):
    """A mailbox that messages are synced from."""

    id: int
    email: str
    provider: str
    display_name: str
    lookback_days: int
    last_synced_at: datetime.datetime | None
    last_sync_error: str


class MailLabelOut(Schema):
    """A label (or folder, keyword or category) of one account's messages."""

    id: int
    account_id: int
    label_id: str
    name: str
    type: str


class MailAddress(Schema):
    name: str = ""
    address: str = ""


class MailMessageOut(Schema):
    """One message's metadata. ``labels`` are ``MailLabelOut`` ids."""

    id: int
    account_id: int
    provider_message_id: str
    thread_id: str
    message_id_header: str
    from_name: str
    from_address: str
    to: list[MailAddress]
    cc: list[MailAddress]
    bcc: list[MailAddress]
    subject: str
    date_header: datetime.datetime | None
    received_at: datetime.datetime
    is_read: bool
    size_estimate: int | None
    labels: list[int]
    first_seen: datetime.datetime
    last_synced: datetime.datetime
    gone: bool


class MailAttachmentOut(Schema):
    """An attachment's metadata; its content isn't stored."""

    id: int
    message_id: int
    filename: str
    mime_type: str
    size: int | None


class GmailConnectionOut(Schema):
    """A Gmail account's OAuth client, and whether it's connected. Never its
    client secret or refresh token."""

    id: int
    account_id: int
    client_id: str
    project_id: str
    connected_at: datetime.datetime | None
    needs_reconnect: bool


def _account_out(account: MailAccount) -> MailAccountOut:
    return MailAccountOut(
        id=account.pk,
        email=account.email,
        provider=account.provider,
        display_name=account.display_name,
        lookback_days=account.lookback_days,
        last_synced_at=account.last_synced_at,
        last_sync_error=account.last_sync_error,
    )


def _message_out(message: MailMessage) -> MailMessageOut:
    return MailMessageOut(
        id=message.pk,
        account_id=message.account_id,
        provider_message_id=message.provider_message_id,
        thread_id=message.thread_id,
        message_id_header=message.message_id_header,
        from_name=message.from_name,
        from_address=message.from_address,
        to=message.to,
        cc=message.cc,
        bcc=message.bcc,
        subject=message.subject,
        date_header=message.date_header,
        received_at=message.received_at,
        is_read=message.is_read,
        size_estimate=message.size_estimate,
        # From the prefetch, so ordered in Python.
        labels=sorted(label.pk for label in message.labels.all()),
        first_seen=message.first_seen,
        last_synced=message.last_synced,
        gone=message.gone,
    )


@router.get("/accounts", response=Page[MailAccountOut])
def list_mail_accounts(request: HttpRequest, page: Query[PageParams]) -> Page[MailAccountOut]:
    """Every mail account, by email address."""
    queryset = MailAccount.objects.order_by("email", "pk")
    items = [_account_out(account) for account in queryset[page.offset : page.offset + page.limit]]
    return Page[MailAccountOut](count=queryset.count(), items=items)


@router.get("/accounts/{account_id}", response=MailAccountOut)
def get_mail_account(request: HttpRequest, account_id: int) -> MailAccountOut:
    """One mail account, by id."""
    return _account_out(get_object_or_404(MailAccount, pk=account_id))


@router.get("/labels", response=Page[MailLabelOut])
def list_mail_labels(
    request: HttpRequest, page: Query[PageParams], account_id: int | None = None
) -> Page[MailLabelOut]:
    """Every label, by account then name: only ``account_id``'s if given."""
    queryset = MailLabel.objects.order_by("account_id", "name", "pk")
    if account_id is not None:
        queryset = queryset.filter(account_id=account_id)
    items = [
        MailLabelOut(
            id=label.pk, account_id=label.account_id, label_id=label.label_id, name=label.name, type=label.type
        )
        for label in queryset[page.offset : page.offset + page.limit]
    ]
    return Page[MailLabelOut](count=queryset.count(), items=items)


@router.get("/messages", response=Page[MailMessageOut])
def list_mail_messages(
    request: HttpRequest, page: Query[PageParams], account_id: int | None = None
) -> Page[MailMessageOut]:
    """Every message, most recently received first: only ``account_id``'s if given."""
    queryset = MailMessage.objects.order_by("-received_at", "-pk")
    if account_id is not None:
        queryset = queryset.filter(account_id=account_id)
    window = queryset.prefetch_related("labels")[page.offset : page.offset + page.limit]
    return Page[MailMessageOut](count=queryset.count(), items=[_message_out(message) for message in window])


@router.get("/messages/{message_id}", response=MailMessageOut)
def get_mail_message(request: HttpRequest, message_id: int) -> MailMessageOut:
    """One message, by id."""
    return _message_out(get_object_or_404(MailMessage.objects.prefetch_related("labels"), pk=message_id))


@router.get("/attachments", response=Page[MailAttachmentOut])
def list_mail_attachments(
    request: HttpRequest, page: Query[PageParams], message_id: int | None = None
) -> Page[MailAttachmentOut]:
    """Every attachment, by message then filename: only ``message_id``'s if given."""
    queryset = MailAttachment.objects.order_by("message_id", "filename", "pk")
    if message_id is not None:
        queryset = queryset.filter(message_id=message_id)
    items = [
        MailAttachmentOut(
            id=attachment.pk,
            message_id=attachment.message_id,
            filename=attachment.filename,
            mime_type=attachment.mime_type,
            size=attachment.size,
        )
        for attachment in queryset[page.offset : page.offset + page.limit]
    ]
    return Page[MailAttachmentOut](count=queryset.count(), items=items)


def _gmail_connection_out(connection: GmailConnection) -> GmailConnectionOut:
    return GmailConnectionOut(
        id=connection.pk,
        account_id=connection.account_id,
        client_id=connection.client_id,
        project_id=connection.project_id,
        connected_at=connection.connected_at,
        needs_reconnect=connection.needs_reconnect,
    )


@router.get("/gmail-connections", response=Page[GmailConnectionOut])
def list_gmail_connections(request: HttpRequest, page: Query[PageParams]) -> Page[GmailConnectionOut]:
    """Every Gmail connection, by account."""
    queryset = GmailConnection.objects.order_by("account_id", "pk")
    items = [_gmail_connection_out(connection) for connection in queryset[page.offset : page.offset + page.limit]]
    return Page[GmailConnectionOut](count=queryset.count(), items=items)


@router.get("/gmail-connections/{connection_id}", response=GmailConnectionOut)
def get_gmail_connection(request: HttpRequest, connection_id: int) -> GmailConnectionOut:
    """One Gmail connection, by id."""
    return _gmail_connection_out(get_object_or_404(GmailConnection, pk=connection_id))
