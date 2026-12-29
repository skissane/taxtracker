"""Tests for mailtracker/sync.py, with a fake adapter."""

import dataclasses
import datetime
from collections.abc import Sequence
from typing import Any, override
from unittest import mock

from django.test import TestCase

from lifetracker.mailtracker import sync
from lifetracker.mailtracker.models import MailAccount, MailAttachment, MailLabel, MailMessage
from lifetracker.mailtracker.sync import AttachmentInfo, LabelInfo, Mailbox, MessageInfo, MessageState
from tests.mailtracker.factories import make_message

NOW = datetime.datetime(2026, 12, 29, 12, 0, tzinfo=datetime.UTC)
INBOX = LabelInfo("INBOX", "INBOX", MailLabel.Type.SYSTEM)
WORK = LabelInfo("Label_1", "Work", MailLabel.Type.USER)


def info(
    provider_message_id: str,
    *,
    is_read: bool = False,
    label_ids: frozenset[str] = frozenset({"INBOX"}),
    received_at: datetime.datetime = NOW - datetime.timedelta(days=1),
    **fields: Any,
) -> MessageInfo:
    return MessageInfo(
        provider_message_id=provider_message_id, is_read=is_read, label_ids=label_ids, received_at=received_at, **fields
    )


@dataclasses.dataclass
class FakeAdapter:
    """A provider with ``mail``; ``fetched`` records which ids were asked for how."""

    mail: dict[str, MessageInfo]
    label_list: list[LabelInfo] = dataclasses.field(default_factory=lambda: [INBOX, WORK])
    fail: Exception | None = None
    since: datetime.datetime | None = None
    fetched: dict[str, list[str]] = dataclasses.field(default_factory=lambda: {"messages": [], "states": []})

    def labels(self) -> list[LabelInfo]:
        return self.label_list

    def message_ids(self, since: datetime.datetime) -> list[str]:
        self.since = since
        return [i for i, m in self.mail.items() if m.received_at > since]

    def messages(self, ids: Sequence[str]) -> list[MessageInfo]:
        if self.fail is not None:
            raise self.fail
        self.fetched["messages"] += ids
        return [self.mail[i] for i in ids]

    def states(self, ids: Sequence[str]) -> list[MessageState]:
        self.fetched["states"] += ids
        return [MessageState(i, self.mail[i].is_read, self.mail[i].label_ids) for i in ids]


class SyncTests(TestCase):
    @override
    def setUp(self) -> None:
        self.account = MailAccount.objects.create(email="me@example.com", lookback_days=7)

    def _sync(self, adapter: FakeAdapter, lookback_days: int | None = None) -> sync.SyncResult:
        return sync.sync(self.account, lambda: adapter, lookback_days, now=lambda: NOW)

    def test_stores_new_messages(self) -> None:
        adapter = FakeAdapter(
            {
                "m1": info(
                    "m1",
                    thread_id="t1",
                    message_id_header="<a@example.com>",
                    sender=Mailbox("Shop", "shop@example.com"),
                    to=[Mailbox("", "me@example.com")],
                    subject="Invoice",
                    date_header=NOW - datetime.timedelta(days=1, minutes=1),
                    size_estimate=5000,
                    label_ids=frozenset({"INBOX", "Label_1", "Label_unknown"}),
                    attachments=[AttachmentInfo("invoice.pdf", "application/pdf", 1234)],
                )
            }
        )
        result = self._sync(adapter)
        self.assertEqual(str(result), "1 new, 0 updated, 0 gone")
        self.assertEqual(adapter.since, NOW - datetime.timedelta(days=7))
        message = MailMessage.objects.get()
        self.assertEqual(
            (message.thread_id, message.from_name, message.from_address, message.subject, message.size_estimate),
            ("t1", "Shop", "shop@example.com", "Invoice", 5000),
        )
        self.assertEqual(message.to, [{"name": "", "address": "me@example.com"}])
        self.assertEqual(message.last_synced, NOW)
        self.assertFalse(message.is_read)
        self.assertEqual(sorted(label.name for label in message.labels.all()), ["INBOX", "Work"])
        attachment = MailAttachment.objects.get()
        self.assertEqual((attachment.filename, attachment.size), ("invoice.pdf", 1234))
        self.account.refresh_from_db()
        self.assertEqual(self.account.last_synced_at, NOW)
        self.assertEqual(MailLabel.objects.get(label_id="INBOX").type, MailLabel.Type.SYSTEM)

    def test_updates_stored_messages_and_marks_gone(self) -> None:
        recent = NOW - datetime.timedelta(days=2)
        kept = make_message(self.account, "kept", received_at=recent, gone=True)
        deleted = make_message(self.account, "deleted", received_at=recent)
        old = make_message(self.account, "old", received_at=NOW - datetime.timedelta(days=30))
        adapter = FakeAdapter({"kept": info("kept", is_read=True, label_ids=frozenset({"Label_1"}))})
        self.assertEqual(str(self._sync(adapter)), "0 new, 1 updated, 1 gone")
        self.assertEqual(adapter.fetched, {"messages": [], "states": ["kept"]})
        kept.refresh_from_db()
        self.assertTrue(kept.is_read)
        self.assertFalse(kept.gone)
        self.assertEqual([label.name for label in kept.labels.all()], ["Work"])
        deleted.refresh_from_db()
        self.assertTrue(deleted.gone)
        old.refresh_from_db()
        self.assertFalse(old.gone)

    def test_chunks_lookups(self) -> None:
        recent = NOW - datetime.timedelta(days=2)
        for name in ("a", "b", "c", "d"):
            make_message(self.account, name, received_at=recent)
        adapter = FakeAdapter({name: info(name) for name in ("a", "b", "new")})
        with (
            mock.patch.object(sync, "_IN_CHUNK_SIZE", 1),
            mock.patch.object(sync, "_chunks", wraps=sync._chunks) as chunks,
        ):
            self.assertEqual(str(self._sync(adapter)), "1 new, 2 updated, 2 gone")
        # The listed ids, then the unseen stored ones.
        self.assertEqual([len(call.args[0]) for call in chunks.call_args_list], [3, 2])
        self.assertEqual(
            set(MailMessage.objects.filter(gone=True).values_list("provider_message_id", flat=True)), {"c", "d"}
        )

    def test_lookback_override(self) -> None:
        adapter = FakeAdapter({"m1": info("m1", received_at=NOW - datetime.timedelta(days=20))})
        self.assertEqual(self._sync(adapter).new, 0)
        self.assertEqual(self._sync(adapter, lookback_days=30).new, 1)
        self.assertEqual(adapter.since, NOW - datetime.timedelta(days=30))

    def test_refreshes_labels(self) -> None:
        stale = MailLabel.objects.create(account=self.account, label_id="Label_old", name="Old")
        renamed = MailLabel.objects.create(account=self.account, label_id="Label_1", name="Wrok")
        self._sync(FakeAdapter({}))
        self.assertFalse(MailLabel.objects.filter(pk=stale.pk).exists())
        renamed.refresh_from_db()
        self.assertEqual(renamed.name, "Work")
        self.assertEqual(MailLabel.objects.filter(account=self.account).count(), 2)

    def test_labels_are_the_accounts_own(self) -> None:
        other = MailAccount.objects.create(email="other@example.com")
        other_inbox = MailLabel.objects.create(account=other, label_id="INBOX", name="INBOX")
        self._sync(FakeAdapter({"m1": info("m1")}))
        message = MailMessage.objects.get()
        self.assertEqual([label.account for label in message.labels.all()], [self.account])
        with self.assertRaisesRegex(ValueError, "another account"):
            sync.set_labels(message, [other_inbox])

    def test_failure_records_error_and_changes_nothing(self) -> None:
        self.account.last_synced_at = NOW - datetime.timedelta(days=1)
        self.account.save()
        adapter = FakeAdapter({"m1": info("m1")}, fail=RuntimeError("Gmail is down"))
        with self.assertRaisesRegex(sync.SyncError, "Gmail is down"), self.assertLogs(sync.logger, "ERROR"):
            self._sync(adapter)
        self.account.refresh_from_db()
        self.assertEqual(self.account.last_sync_error, "Gmail is down")
        self.assertEqual(self.account.last_synced_at, NOW - datetime.timedelta(days=1))
        self.assertFalse(MailLabel.objects.exists())
        # A later sync clears the error.
        adapter.fail = None
        self._sync(adapter)
        self.account.refresh_from_db()
        self.assertEqual(self.account.last_sync_error, "")

    def test_failure_to_connect(self) -> None:
        def connect() -> FakeAdapter:
            raise KeyError

        with self.assertRaisesRegex(sync.SyncError, "KeyError"), self.assertLogs(sync.logger, "ERROR"):
            sync.sync(self.account, connect)
        self.account.refresh_from_db()
        self.assertEqual(self.account.last_sync_error, "KeyError()")
