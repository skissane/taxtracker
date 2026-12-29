"""Tests for mailtracker/sync.py, with a fake adapter."""

import dataclasses
import datetime
from collections.abc import Sequence
from typing import Any, override
from unittest import mock

from django.test import TestCase

from lifetracker.mailtracker import sync
from lifetracker.mailtracker.models import (
    MailAccount,
    MailAttachment,
    MailingList,
    MailLabel,
    MailMessage,
    MailSyncRun,
)
from lifetracker.mailtracker.sync import AttachmentInfo, Changes, LabelInfo, Mailbox, MessageInfo, MessageState, Usage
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
    position: str = "h2"
    # What changes() answers, for any cursor.
    history: Changes | None = None
    asked_changes: list[str] = dataclasses.field(default_factory=list)

    def labels(self) -> list[LabelInfo]:
        return self.label_list

    def cursor(self) -> str:
        return self.position

    def changes(self, cursor: str) -> Changes | None:
        self.asked_changes.append(cursor)
        return self.history

    def message_ids(self, since: datetime.datetime) -> list[str]:
        self.since = since
        return [i for i, m in self.mail.items() if m.received_at > since]

    def messages(self, ids: Sequence[str]) -> list[MessageInfo]:
        if self.fail is not None:
            raise self.fail
        self.fetched["messages"] += ids
        return [self.mail[i] for i in ids if i in self.mail]

    def states(self, ids: Sequence[str]) -> list[MessageState]:
        self.fetched["states"] += ids
        return [
            MessageState(i, m.is_read, m.label_ids, m.list_id_header, m.list_unsubscribe)
            for i in ids
            if (m := self.mail.get(i)) is not None
        ]

    def usage(self) -> Usage:
        return Usage(quota_units=123, wait_seconds=4.5)


def run_sync(
    account: MailAccount,
    adapter: FakeAdapter,
    lookback_days: int | None = None,
    kind: MailSyncRun.Kind = MailSyncRun.Kind.FULL,
) -> MailSyncRun:
    """A run started at NOW, done with ``adapter``, finishing 90 seconds later."""
    run = MailSyncRun.objects.create(account=account, kind=kind, lookback_days=lookback_days, started_at=NOW)
    try:
        sync.run(run, lambda: adapter, now=lambda: NOW + datetime.timedelta(seconds=90))
    finally:
        account.refresh_from_db()
    run.refresh_from_db()
    return run


class SyncTests(TestCase):
    @override
    def setUp(self) -> None:
        self.account = MailAccount.objects.create(email="me@example.com", lookback_days=7)

    def _sync(self, adapter: FakeAdapter, lookback_days: int | None = None) -> MailSyncRun:
        return run_sync(self.account, adapter, lookback_days)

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
        run = self._sync(adapter)
        self.assertEqual(sync.summary(run), "1 new, 0 updated, 0 gone")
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
        self.assertEqual(self.account.last_synced_at, NOW)
        self.assertEqual(MailLabel.objects.get(label_id="INBOX").type, MailLabel.Type.SYSTEM)

    def test_records_run(self) -> None:
        run = self._sync(FakeAdapter({"m1": info("m1"), "m2": info("m2")}))
        self.assertEqual(run.status, MailSyncRun.Status.SUCCEEDED)
        self.assertEqual(run.duration(), datetime.timedelta(seconds=90))
        self.assertEqual((run.to_fetch, run.fetched, run.new), (2, 2, 2))
        self.assertEqual((run.quota_units, run.wait_seconds, run.error), (123, 4.5, ""))
        self.assertEqual(self.account.sync_cursor, "h2")

    def test_updates_stored_messages_and_marks_gone(self) -> None:
        recent = NOW - datetime.timedelta(days=2)
        kept = make_message(self.account, "kept", received_at=recent, gone=True)
        deleted = make_message(self.account, "deleted", received_at=recent)
        old = make_message(self.account, "old", received_at=NOW - datetime.timedelta(days=30))
        adapter = FakeAdapter({"kept": info("kept", is_read=True, label_ids=frozenset({"Label_1"}))})
        self.assertEqual(sync.summary(self._sync(adapter)), "0 new, 1 updated, 1 gone")
        self.assertEqual(adapter.fetched, {"messages": [], "states": ["kept"]})
        kept.refresh_from_db()
        self.assertTrue(kept.is_read)
        self.assertFalse(kept.gone)
        self.assertEqual([label.name for label in kept.labels.all()], ["Work"])
        deleted.refresh_from_db()
        self.assertTrue(deleted.gone)
        old.refresh_from_db()
        self.assertFalse(old.gone)

    def test_stores_mailing_lists(self) -> None:
        header = "Announce <Announce.Example.COM>"
        adapter = FakeAdapter(
            {
                "m1": info("m1", list_id_header=header, list_unsubscribe="<mailto:leave@example.com>"),
                "m2": info("m2", list_id_header="<announce.example.com>"),
                "m3": info("m3"),
            }
        )
        self._sync(adapter)
        announce = MailingList.objects.get()
        self.assertEqual((announce.list_id, announce.name), ("announce.example.com", "Announce"))
        m1, m2, m3 = MailMessage.objects.order_by("provider_message_id")
        self.assertEqual((m1.mailing_list, m1.list_id_header), (announce, header))
        self.assertEqual(m1.list_unsubscribe, "<mailto:leave@example.com>")
        self.assertEqual(m2.mailing_list, announce)
        self.assertIsNone(m3.mailing_list)

    def test_fills_in_mailing_lists_of_stored_messages(self) -> None:
        stored = make_message(self.account, "m1", received_at=NOW - datetime.timedelta(days=2))
        adapter = FakeAdapter(
            {"m1": info("m1", list_id_header="<news.example.com>", list_unsubscribe="<https://example.com/leave>")}
        )
        self.assertEqual(self._sync(adapter).updated, 1)
        stored.refresh_from_db()
        self.assertEqual(stored.mailing_list, MailingList.objects.get(list_id="news.example.com"))
        self.assertEqual(stored.list_id_header, "<news.example.com>")
        self.assertEqual(stored.list_unsubscribe, "<https://example.com/leave>")

    def test_chunks_lookups(self) -> None:
        recent = NOW - datetime.timedelta(days=2)
        for name in ("a", "b", "c", "d"):
            make_message(self.account, name, received_at=recent)
        adapter = FakeAdapter({name: info(name) for name in ("a", "b", "new")})
        with (
            mock.patch.object(sync, "_IN_CHUNK_SIZE", 1),
            mock.patch.object(sync, "_chunks", wraps=sync._chunks) as chunks,
        ):
            self.assertEqual(sync.summary(self._sync(adapter)), "1 new, 2 updated, 2 gone")
        # The listed ids, then the unseen stored ones.
        self.assertEqual([len(call.args[0]) for call in chunks.call_args_list], [3, 2])
        self.assertEqual(
            set(MailMessage.objects.filter(gone=True).values_list("provider_message_id", flat=True)), {"c", "d"}
        )

    def test_fetches_and_writes_in_batches(self) -> None:
        adapter = FakeAdapter({f"m{i}": info(f"m{i}") for i in range(5)})
        progress: list[tuple[int, int]] = []

        def messages(ids: Sequence[str]) -> list[MessageInfo]:
            run = MailSyncRun.objects.get()
            progress.append((run.fetched, MailMessage.objects.count()))
            return FakeAdapter.messages(adapter, ids)

        with mock.patch.object(sync, "BATCH_SIZE", 2), mock.patch.object(adapter, "messages", side_effect=messages):
            run = self._sync(adapter)
        self.assertEqual(progress, [(0, 0), (2, 2), (4, 4)])
        self.assertEqual((run.to_fetch, run.fetched, run.new), (5, 5, 5))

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

    def test_failure_records_error_and_keeps_cursor(self) -> None:
        self.account.last_synced_at = NOW - datetime.timedelta(days=1)
        self.account.sync_cursor = "h1"
        self.account.save()
        adapter = FakeAdapter({"m1": info("m1")}, fail=RuntimeError("Gmail is down"))
        with self.assertRaisesRegex(sync.SyncError, "Gmail is down"), self.assertLogs(sync.logger, "ERROR"):
            self._sync(adapter)
        self.assertEqual(self.account.last_sync_error, "Gmail is down")
        self.assertEqual(self.account.last_synced_at, NOW - datetime.timedelta(days=1))
        self.assertEqual(self.account.sync_cursor, "h1")
        run = MailSyncRun.objects.get()
        self.assertEqual((run.status, run.error, run.quota_units), (MailSyncRun.Status.FAILED, "Gmail is down", 123))
        self.assertEqual(run.finished_at, NOW + datetime.timedelta(seconds=90))
        # A later sync clears the error.
        adapter.fail = None
        self._sync(adapter)
        self.assertEqual(self.account.last_sync_error, "")

    def test_failure_keeps_batches_already_written(self) -> None:
        adapter = FakeAdapter({"m1": info("m1"), "m2": info("m2")})
        real_messages = adapter.messages
        calls: list[Sequence[str]] = []

        def messages(ids: Sequence[str]) -> list[MessageInfo]:
            calls.append(ids)
            if len(calls) == 2:
                raise RuntimeError("Gmail is down")
            return real_messages(ids)

        with (
            mock.patch.object(sync, "BATCH_SIZE", 1),
            mock.patch.object(adapter, "messages", side_effect=messages),
            self.assertRaises(sync.SyncError),
            self.assertLogs(sync.logger, "ERROR"),
        ):
            self._sync(adapter)
        self.assertEqual(list(MailMessage.objects.values_list("provider_message_id", flat=True)), ["m1"])
        self.assertEqual(MailSyncRun.objects.get().new, 1)

    def test_failure_to_connect(self) -> None:
        def connect() -> FakeAdapter:
            raise KeyError

        run = MailSyncRun.objects.create(account=self.account)
        with self.assertRaisesRegex(sync.SyncError, "KeyError"), self.assertLogs(sync.logger, "ERROR"):
            sync.run(run, connect)
        self.account.refresh_from_db()
        self.assertEqual(self.account.last_sync_error, "KeyError()")
        run.refresh_from_db()
        self.assertEqual((run.status, run.quota_units), (MailSyncRun.Status.FAILED, None))


class IncrementalSyncTests(TestCase):
    @override
    def setUp(self) -> None:
        self.account = MailAccount.objects.create(email="me@example.com", lookback_days=7, sync_cursor="h1")
        self.recent = NOW - datetime.timedelta(days=2)

    def _sync(self, adapter: FakeAdapter) -> MailSyncRun:
        return run_sync(self.account, adapter, kind=MailSyncRun.Kind.INCREMENTAL)

    def test_fetches_only_changes(self) -> None:
        changed = make_message(self.account, "changed", received_at=self.recent)
        make_message(self.account, "untouched", received_at=self.recent)
        trashed = make_message(self.account, "trashed", received_at=self.recent)
        deleted = make_message(self.account, "deleted", received_at=self.recent)
        adapter = FakeAdapter(
            {"new": info("new"), "changed": info("changed", is_read=True), "untouched": info("untouched")},
            history=Changes(
                added=["new"],
                changed=["changed", "trashed", "never-stored"],
                deleted=["deleted", "never-stored-deleted"],
                cursor="h9",
            ),
        )
        run = self._sync(adapter)
        self.assertEqual(adapter.asked_changes, ["h1"])
        self.assertIsNone(adapter.since)
        self.assertEqual(adapter.fetched, {"messages": ["new"], "states": ["changed", "trashed"]})
        self.assertEqual(sync.summary(run), "1 new, 1 updated, 2 gone")
        self.assertEqual((run.kind, run.to_fetch), (MailSyncRun.Kind.INCREMENTAL, 3))
        self.assertEqual(self.account.sync_cursor, "h9")
        changed.refresh_from_db()
        self.assertTrue(changed.is_read)
        self.assertEqual(
            set(MailMessage.objects.filter(gone=True).values_list("pk", flat=True)), {trashed.pk, deleted.pk}
        )

    def test_added_message_already_stored_is_updated(self) -> None:
        make_message(self.account, "back", received_at=self.recent, gone=True)
        adapter = FakeAdapter(
            {"back": info("back")}, history=Changes(added=["back"], changed=[], deleted=[], cursor="h9")
        )
        run = self._sync(adapter)
        self.assertEqual(sync.summary(run), "0 new, 1 updated, 0 gone")
        self.assertFalse(MailMessage.objects.get().gone)

    def test_expired_cursor_falls_back_to_full(self) -> None:
        adapter = FakeAdapter({"m1": info("m1")}, history=None)
        run = self._sync(adapter)
        self.assertEqual((run.kind, run.lookback_days), (MailSyncRun.Kind.FULL, 7))
        self.assertEqual(adapter.since, NOW - datetime.timedelta(days=7))
        self.assertEqual((run.new, self.account.sync_cursor), (1, "h2"))

    def test_no_cursor_falls_back_to_full(self) -> None:
        self.account.sync_cursor = ""
        self.account.save()
        adapter = FakeAdapter({"m1": info("m1")}, history=Changes([], [], [], "h9"))
        run = self._sync(adapter)
        self.assertEqual(adapter.asked_changes, [])
        self.assertEqual((run.kind, run.new), (MailSyncRun.Kind.FULL, 1))
