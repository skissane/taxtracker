"""Syncing a mail account's message metadata from its provider (issue #451).

The engine here is provider-neutral: it works out the cutoff, stores labels,
messages and attachments, updates read status and labels, marks messages
"gone", and records the sync's outcome on the account. A provider's adapter
(``MailAdapter``) only reads from the provider, returning the dataclasses
below, and leaves out what the provider says isn't mail to track, such as
Gmail's spam, trash and drafts. So another provider needs only an adapter.

The engine reads everything from the adapter before it writes anything, in
one transaction, so a failed sync changes nothing but the account's
``last_sync_error``, and the database isn't locked while the provider is slow.
"""

import dataclasses
import datetime
import logging
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Protocol, override

from django.db import transaction
from django.utils import timezone

from lifetracker.mailtracker.models import MailAccount, MailAttachment, MailLabel, MailMessage

logger = logging.getLogger(__name__)
# SQLite allows 32,766 parameters a statement, but older builds only 999.
_IN_CHUNK_SIZE = 500


@dataclasses.dataclass(frozen=True)
class LabelInfo:
    label_id: str
    name: str
    type: MailLabel.Type


@dataclasses.dataclass(frozen=True)
class AttachmentInfo:
    filename: str
    mime_type: str
    size: int | None


@dataclasses.dataclass(frozen=True)
class Mailbox:
    """A display name and address, what RFC 5322 calls a mailbox."""

    name: str
    address: str


@dataclasses.dataclass(frozen=True)
class MessageState:
    """What can change on a message the sync already has."""

    provider_message_id: str
    is_read: bool
    label_ids: frozenset[str]


@dataclasses.dataclass(frozen=True, kw_only=True)
class MessageInfo(MessageState):
    """A message the sync hasn't seen before."""

    thread_id: str = ""
    message_id_header: str = ""
    sender: Mailbox = Mailbox("", "")
    to: Sequence[Mailbox] = ()
    cc: Sequence[Mailbox] = ()
    bcc: Sequence[Mailbox] = ()
    subject: str = ""
    date_header: datetime.datetime | None = None
    received_at: datetime.datetime
    size_estimate: int | None = None
    attachments: Sequence[AttachmentInfo] = ()


class MailAdapter(Protocol):
    """Reads one account's mail from its provider."""

    def labels(self) -> list[LabelInfo]:
        """Every label the account has."""
        ...

    def message_ids(self, since: datetime.datetime) -> list[str]:
        """The ids of the messages received since ``since``."""
        ...

    def messages(self, ids: Sequence[str]) -> list[MessageInfo]:
        """The metadata of the messages with ``ids``, leaving out any that
        have gone, or that aren't mail to track."""
        ...

    def states(self, ids: Sequence[str]) -> list[MessageState]:
        """The read status and labels of the messages with ``ids``, leaving
        out the same messages as ``messages``."""
        ...


class SyncError(Exception):
    """A sync failed; the message says why, for the admin to show."""


@dataclasses.dataclass(frozen=True)
class SyncResult:
    new: int
    updated: int
    gone: int

    @override
    def __str__(self) -> str:
        return f"{self.new} new, {self.updated} updated, {self.gone} gone"


def _addresses(addresses: Iterable[Mailbox]) -> list[dict[str, str]]:
    return [{"name": a.name, "address": a.address} for a in addresses]


def set_labels(message: MailMessage, labels: Iterable[MailLabel]) -> None:
    """Give ``message`` exactly ``labels``, all of which must be its account's.

    ``MailMessage.labels`` is a plain many-to-many, so nothing in the database
    stops a message getting another account's label.
    """
    labels = list(labels)
    if any(label.account_id != message.account_id for label in labels):
        raise ValueError(f"A label of another account can't go on {message.provider_message_id}.")
    message.labels.set(labels)


def _store_labels(account: MailAccount, labels: Sequence[LabelInfo]) -> dict[str, MailLabel]:
    """Store the account's labels, deleting those the provider no longer has,
    and return them by ``label_id``."""
    stored = {label.label_id: label for label in MailLabel.objects.filter(account=account)}
    current = {info.label_id for info in labels}
    MailLabel.objects.filter(account=account).exclude(label_id__in=current).delete()
    by_id: dict[str, MailLabel] = {}
    for info in labels:
        label = stored.get(info.label_id) or MailLabel(account=account, label_id=info.label_id)
        if label._state.adding or (label.name, label.type) != (info.name, info.type):
            label.name, label.type = info.name, info.type
            label.save()
        by_id[info.label_id] = label
    return by_id


def _labels_for(state: MessageState, labels: dict[str, MailLabel]) -> list[MailLabel]:
    # A message can briefly have a label that labels() didn't list.
    return [labels[label_id] for label_id in sorted(state.label_ids) if label_id in labels]


def _create_message(
    account: MailAccount, info: MessageInfo, labels: dict[str, MailLabel], now: datetime.datetime
) -> None:
    message = MailMessage.objects.create(
        account=account,
        provider_message_id=info.provider_message_id,
        thread_id=info.thread_id,
        message_id_header=info.message_id_header,
        from_name=info.sender.name,
        from_address=info.sender.address,
        to=_addresses(info.to),
        cc=_addresses(info.cc),
        bcc=_addresses(info.bcc),
        subject=info.subject,
        date_header=info.date_header,
        received_at=info.received_at,
        is_read=info.is_read,
        size_estimate=info.size_estimate,
        last_synced=now,
    )
    set_labels(message, _labels_for(info, labels))
    MailAttachment.objects.bulk_create(
        MailAttachment(message=message, filename=a.filename, mime_type=a.mime_type, size=a.size)
        for a in info.attachments
    )


def _update_message(
    message: MailMessage, state: MessageState, labels: dict[str, MailLabel], now: datetime.datetime
) -> None:
    message.is_read = state.is_read
    message.gone = False
    message.last_synced = now
    message.save(update_fields=["is_read", "gone", "last_synced"])
    set_labels(message, _labels_for(state, labels))


@dataclasses.dataclass(frozen=True)
class _Fetched:
    """Everything a sync reads from the provider, before it writes anything."""

    labels: list[LabelInfo]
    new: list[MessageInfo]
    states: list[MessageState]
    stored: dict[str, MailMessage]


def _chunks[T](items: Sequence[T]) -> Iterator[Sequence[T]]:
    """``items`` in slices small enough for an ``__in`` lookup, inside
    SQLite's limit on a statement's parameters."""
    for start in range(0, len(items), _IN_CHUNK_SIZE):
        yield items[start : start + _IN_CHUNK_SIZE]


def _fetch(account: MailAccount, adapter: MailAdapter, cutoff: datetime.datetime) -> _Fetched:
    labels = adapter.labels()
    ids = list(dict.fromkeys(adapter.message_ids(cutoff)))
    stored = {
        m.provider_message_id: m
        for chunk in _chunks(ids)
        for m in account.messages.filter(provider_message_id__in=chunk)
    }
    new = adapter.messages([i for i in ids if i not in stored])
    states = adapter.states([i for i in ids if i in stored])
    return _Fetched(labels, new, states, stored)


def _store(account: MailAccount, fetched: _Fetched, cutoff: datetime.datetime, now: datetime.datetime) -> SyncResult:
    labels = _store_labels(account, fetched.labels)
    for info in fetched.new:
        _create_message(account, info, labels, now)
    for state in fetched.states:
        _update_message(fetched.stored[state.provider_message_id], state, labels, now)
    seen = {info.provider_message_id for info in fetched.new} | {s.provider_message_id for s in fetched.states}
    in_window = account.messages.filter(received_at__gte=cutoff, gone=False).values_list("pk", "provider_message_id")
    unseen = [pk for pk, provider_message_id in in_window if provider_message_id not in seen]
    gone = sum(MailMessage.objects.filter(pk__in=chunk).update(gone=True) for chunk in _chunks(unseen))
    account.last_synced_at = now
    account.last_sync_error = ""
    account.save(update_fields=["last_synced_at", "last_sync_error"])
    return SyncResult(new=len(fetched.new), updated=len(fetched.states), gone=gone)


def sync(
    account: MailAccount,
    connect: Callable[[], MailAdapter],
    lookback_days: int | None = None,
    now: Callable[[], datetime.datetime] = timezone.now,
) -> SyncResult:
    """Sync ``account``'s messages received in the last ``lookback_days``
    (the account's own ``lookback_days`` by default), with the adapter that
    ``connect`` returns.

    On failure, connecting included, records why in ``last_sync_error``,
    leaves ``last_synced_at`` as it was, and raises ``SyncError``.
    """
    started = now()
    cutoff = started - datetime.timedelta(days=account.lookback_days if lookback_days is None else lookback_days)
    try:
        fetched = _fetch(account, connect(), cutoff)
        with transaction.atomic():
            return _store(account, fetched, cutoff, started)
    except Exception as e:
        logger.exception("Syncing %s failed", account)
        account.last_sync_error = str(e) or repr(e)
        account.save(update_fields=["last_sync_error"])
        raise SyncError(account.last_sync_error) from e
