"""Syncing a mail account's message metadata from its provider (issues #451 and #455).

The engine here is provider-neutral: it works out what to fetch, stores labels,
messages and attachments, updates read status and labels, marks messages
"gone", and records what it did on a ``MailSyncRun``. A provider's adapter
(``MailAdapter``) only reads from the provider, returning the dataclasses
below, and leaves out what the provider says isn't mail to track, such as
Gmail's spam, trash and drafts. So another provider needs only an adapter.

A full sync checks every message received in the run's window. An incremental
one checks only the messages the provider says changed since the cursor the
last sync stored, and falls back to a full sync of the account's
``lookback_days`` when there's no cursor or the provider has expired it.

The engine fetches and writes ``BATCH_SIZE`` messages at a time, each batch in
its own transaction, so the database isn't locked while the provider is slow,
and the run's page can show progress. A failed sync keeps the batches it
wrote, but not the cursor, so the next sync checks them again. It marks
messages gone, and stores the new cursor, only once every batch is done.
"""

import dataclasses
import datetime
import logging
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Protocol

from django.db import transaction
from django.utils import timezone

from lifetracker.mailtracker.mailing_lists import mailing_list_for
from lifetracker.mailtracker.models import MailAccount, MailAttachment, MailLabel, MailMessage, MailSyncRun

logger = logging.getLogger(__name__)
# SQLite allows 32,766 parameters a statement, but older builds only 999.
_IN_CHUNK_SIZE = 500
# Messages fetched, then written, at a time.
BATCH_SIZE = 100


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
    """What can change on a message the sync already has, and its mailing list
    headers, so a sync fills them in on messages stored before it fetched them."""

    provider_message_id: str
    is_read: bool
    label_ids: frozenset[str]
    list_id_header: str = ""
    list_unsubscribe: str = ""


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


@dataclasses.dataclass(frozen=True)
class Changes:
    """What changed in a mailbox since a cursor: messages added, messages whose
    labels or read status changed, and messages deleted, by id. Each id is in
    at most one of them. ``cursor`` is where the next incremental sync starts."""

    added: Sequence[str]
    changed: Sequence[str]
    deleted: Sequence[str]
    cursor: str


@dataclasses.dataclass(frozen=True)
class Usage:
    """What an adapter has used of the provider: its quota units, if it
    counts them, and the time it waited, for its quota or after errors."""

    quota_units: int | None
    wait_seconds: float


class MailAdapter(Protocol):
    """Reads one account's mail from its provider."""

    def labels(self) -> list[LabelInfo]:
        """Every label the account has."""
        ...

    def cursor(self) -> str:
        """Where the mailbox is now, for a later ``changes()``."""
        ...

    def changes(self, cursor: str) -> Changes | None:
        """What changed since ``cursor``, or None if the provider no longer
        knows, as it has expired the cursor."""
        ...

    def message_ids(self, since: datetime.datetime) -> list[str]:
        """The ids of the messages received since ``since``."""
        ...

    def messages(self, ids: Sequence[str]) -> list[MessageInfo]:
        """The metadata of the messages with ``ids``, leaving out any that
        have gone, or that aren't mail to track."""
        ...

    def states(self, ids: Sequence[str]) -> list[MessageState]:
        """The read status, labels and mailing list headers of the messages
        with ``ids``, leaving out the same messages as ``messages``."""
        ...

    def usage(self) -> Usage:
        """What the adapter has used of the provider so far."""
        ...


class SyncError(Exception):
    """A sync failed; the message says why, for the admin to show."""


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
        list_id_header=info.list_id_header,
        mailing_list=mailing_list_for(info.list_id_header, info.received_at),
        list_unsubscribe=info.list_unsubscribe,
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
    message.list_id_header = state.list_id_header
    message.mailing_list = mailing_list_for(state.list_id_header, message.received_at)
    message.list_unsubscribe = state.list_unsubscribe
    message.save(update_fields=["is_read", "gone", "last_synced", "list_id_header", "mailing_list", "list_unsubscribe"])
    set_labels(message, _labels_for(state, labels))


def _chunks[T](items: Sequence[T]) -> Iterator[Sequence[T]]:
    """``items`` in slices small enough for an ``__in`` lookup, inside
    SQLite's limit on a statement's parameters."""
    for start in range(0, len(items), _IN_CHUNK_SIZE):
        yield items[start : start + _IN_CHUNK_SIZE]


@dataclasses.dataclass(frozen=True)
class _Plan:
    """What a sync is to fetch, and how it then finds the messages gone."""

    new_ids: list[str]
    stored_ids: list[str]
    cursor: str
    # A full sync's window: stored messages received since then that it
    # doesn't see are gone.
    cutoff: datetime.datetime | None = None
    # An incremental sync's messages the provider deleted.
    deleted_ids: Sequence[str] = ()


def _stored_ids(account: MailAccount, ids: Sequence[str]) -> set[str]:
    return {
        provider_message_id
        for chunk in _chunks(ids)
        for provider_message_id in account.messages.filter(provider_message_id__in=chunk).values_list(
            "provider_message_id", flat=True
        )
    }


def _batches(ids: Sequence[str]) -> Iterator[Sequence[str]]:
    for start in range(0, len(ids), BATCH_SIZE):
        yield ids[start : start + BATCH_SIZE]


class _Sync:
    """One run of the engine, recording its progress on ``run``."""

    def __init__(self, run: MailSyncRun, adapter: MailAdapter, now: Callable[[], datetime.datetime]) -> None:
        self.run = run
        self.account = run.account
        self.adapter = adapter
        self.now = now
        self.seen: set[str] = set()

    def _save_run(self, *fields: str) -> None:
        # Never heartbeat_at, which the heartbeat thread sets.
        self.run.save(update_fields=list(fields))

    def _plan(self) -> _Plan:
        if self.run.kind == MailSyncRun.Kind.INCREMENTAL:
            changes = self.adapter.changes(self.account.sync_cursor) if self.account.sync_cursor else None
            if changes is not None:
                return self._incremental_plan(changes)
            logger.info("No usable sync cursor for %s; syncing in full", self.account)
            self.run.kind = MailSyncRun.Kind.FULL
            self.run.lookback_days = self.account.lookback_days
            self._save_run("kind", "lookback_days")
        lookback_days = self.account.lookback_days if self.run.lookback_days is None else self.run.lookback_days
        cutoff = self.run.started_at - datetime.timedelta(days=lookback_days)
        # Before listing, so the next sync sees whatever changes meanwhile.
        cursor = self.adapter.cursor()
        ids = list(dict.fromkeys(self.adapter.message_ids(cutoff)))
        stored = _stored_ids(self.account, ids)
        return _Plan(
            new_ids=[i for i in ids if i not in stored],
            stored_ids=[i for i in ids if i in stored],
            cursor=cursor,
            cutoff=cutoff,
        )

    def _incremental_plan(self, changes: Changes) -> _Plan:
        stored = _stored_ids(self.account, [*changes.added, *changes.changed, *changes.deleted])
        return _Plan(
            # A label change on a message the sync never stored, such as one
            # older than the window, isn't a reason to store it.
            new_ids=[i for i in changes.added if i not in stored],
            stored_ids=[i for i in [*changes.added, *changes.changed] if i in stored],
            cursor=changes.cursor,
            deleted_ids=[i for i in changes.deleted if i in stored],
        )

    def _fetch_new(self, ids: Sequence[str], labels: dict[str, MailLabel]) -> None:
        for batch in _batches(ids):
            infos = self.adapter.messages(batch)
            with transaction.atomic():
                for info in infos:
                    _create_message(self.account, info, labels, self.run.started_at)
                self.run.new += len(infos)
                self.run.fetched += len(batch)
                self._save_run("new", "fetched")
            self.seen.update(info.provider_message_id for info in infos)

    def _fetch_stored(self, ids: Sequence[str], labels: dict[str, MailLabel]) -> None:
        for batch in _batches(ids):
            states = self.adapter.states(batch)
            with transaction.atomic():
                stored = {m.provider_message_id: m for m in self.account.messages.filter(provider_message_id__in=batch)}
                for state in states:
                    _update_message(stored[state.provider_message_id], state, labels, self.run.started_at)
                self.run.updated += len(states)
                self.run.fetched += len(batch)
                self._save_run("updated", "fetched")
            self.seen.update(state.provider_message_id for state in states)

    def _gone_pks(self, plan: _Plan) -> list[int]:
        """The stored messages, not already gone, that the sync found gone."""
        if plan.cutoff is not None:
            in_window = self.account.messages.filter(received_at__gte=plan.cutoff, gone=False)
            return [pk for pk, i in in_window.values_list("pk", "provider_message_id") if i not in self.seen]
        # Those the provider deleted, and those it now leaves out, such as
        # ones moved to the trash.
        missing = [*plan.deleted_ids, *(i for i in plan.stored_ids if i not in self.seen)]
        return [
            pk
            for chunk in _chunks(missing)
            for pk in self.account.messages.filter(provider_message_id__in=chunk, gone=False).values_list(
                "pk", flat=True
            )
        ]

    def execute(self) -> None:
        label_infos = self.adapter.labels()
        with transaction.atomic():
            labels = _store_labels(self.account, label_infos)
        plan = self._plan()
        self.run.to_fetch = len(plan.new_ids) + len(plan.stored_ids)
        self._save_run("to_fetch")
        self._fetch_new(plan.new_ids, labels)
        self._fetch_stored(plan.stored_ids, labels)
        with transaction.atomic():
            gone = self._gone_pks(plan)
            self.run.gone = sum(MailMessage.objects.filter(pk__in=chunk).update(gone=True) for chunk in _chunks(gone))
            self.account.sync_cursor = plan.cursor
            self.account.last_synced_at = self.run.started_at
            self.account.last_sync_error = ""
            self.account.save(update_fields=["sync_cursor", "last_synced_at", "last_sync_error"])
            self._finish(MailSyncRun.Status.SUCCEEDED, "gone")

    def _finish(self, status: MailSyncRun.Status, *fields: str) -> None:
        usage = self.adapter.usage()
        self.run.quota_units, self.run.wait_seconds = usage.quota_units, usage.wait_seconds
        self.run.status = status
        self.run.finished_at = self.now()
        self._save_run("status", "finished_at", "quota_units", "wait_seconds", *fields)


def summary(run: MailSyncRun) -> str:
    """What a run did, in a few words."""
    return f"{run.new} new, {run.updated} updated, {run.gone} gone"


def _fail(run: MailSyncRun, adapter: MailAdapter | None, error: str, now: Callable[[], datetime.datetime]) -> None:
    run.status = MailSyncRun.Status.FAILED
    run.error = error
    run.finished_at = now()
    fields = ["status", "error", "finished_at"]
    if adapter is not None:
        usage = adapter.usage()
        run.quota_units, run.wait_seconds = usage.quota_units, usage.wait_seconds
        fields += ["quota_units", "wait_seconds"]
    run.save(update_fields=fields)
    run.account.last_sync_error = error
    run.account.save(update_fields=["last_sync_error"])


def run(
    sync_run: MailSyncRun,
    connect: Callable[[], MailAdapter],
    now: Callable[[], datetime.datetime] = timezone.now,
) -> None:
    """Do ``sync_run``, which must be running, with the adapter ``connect`` returns.

    On success, marks the run succeeded and updates the account's cursor and
    ``last_synced_at``. On failure, connecting included, records why on the run
    and in the account's ``last_sync_error``, and raises ``SyncError``.
    """
    adapter: MailAdapter | None = None
    try:
        adapter = connect()
        _Sync(sync_run, adapter, now).execute()
    except Exception as e:
        logger.exception("Syncing %s failed", sync_run.account)
        error = str(e) or repr(e)
        _fail(sync_run, adapter, error, now)
        raise SyncError(error) from e
