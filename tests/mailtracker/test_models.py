import datetime
from typing import override

from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone

from lifetracker.mailtracker.models import GmailConnection, MailAccount, MailAttachment, MailLabel, MailSyncRun
from tests.mailtracker.factories import make_message


class MailModelTests(TestCase):
    def test_account_defaults(self) -> None:
        account = MailAccount.objects.create(email="me@example.com")
        self.assertEqual(str(account), "me@example.com")
        self.assertEqual(account.provider, MailAccount.Provider.GMAIL)
        self.assertEqual(account.lookback_days, 7)

    def test_label_str_and_uniqueness(self) -> None:
        account = MailAccount.objects.create(email="me@example.com")
        label = MailLabel.objects.create(account=account, label_id="INBOX", name="INBOX", type=MailLabel.Type.SYSTEM)
        self.assertEqual(str(label), "INBOX (me@example.com)")
        other = MailAccount.objects.create(email="other@example.com")
        MailLabel.objects.create(account=other, label_id="INBOX", name="INBOX")
        with self.assertRaises(IntegrityError):
            MailLabel.objects.create(account=account, label_id="INBOX", name="Inbox again")

    def test_message_str_and_uniqueness(self) -> None:
        account = MailAccount.objects.create(email="me@example.com")
        message = make_message(account, "m1", subject="Hello")
        self.assertEqual(str(message), "Hello")
        self.assertEqual(message.to, [])
        self.assertEqual(str(make_message(account, "m2")), "(no subject)")
        with self.assertRaises(IntegrityError):
            make_message(account, "m1")

    def test_attachment_str(self) -> None:
        message = make_message(MailAccount.objects.create(email="me@example.com"), "m1")
        self.assertEqual(str(MailAttachment.objects.create(message=message, filename="a.pdf")), "a.pdf")
        self.assertEqual(str(MailAttachment.objects.create(message=message)), "(no filename)")


class GmailConnectionTests(TestCase):
    @override
    def setUp(self) -> None:
        self.connection = GmailConnection(account=MailAccount.objects.create(email="me@example.com"), client_id="c")

    def test_str(self) -> None:
        self.assertEqual(str(self.connection), "Gmail connection for me@example.com")

    def test_secrets_stored_encrypted(self) -> None:
        self.assertEqual((self.connection.client_secret(), self.connection.refresh_token()), ("", ""))
        self.connection.set_client_secret("secret-1")
        self.connection.set_refresh_token("refresh-1")
        self.connection.save()
        stored = GmailConnection.objects.get()
        self.assertNotIn("secret-1", stored.encrypted_client_secret)
        self.assertNotIn("refresh-1", stored.encrypted_refresh_token)
        self.assertEqual((stored.client_secret(), stored.refresh_token()), ("secret-1", "refresh-1"))
        stored.set_refresh_token("")
        self.assertEqual(stored.encrypted_refresh_token, "")

    def test_status(self) -> None:
        self.assertEqual(self.connection.status(), "Not connected")
        self.connection.set_client_secret("secret-1")
        self.connection.set_refresh_token("refresh-1")
        self.assertEqual(self.connection.status(), "Connected")
        self.connection.needs_reconnect = True
        self.assertEqual(self.connection.status(), "Needs reconnecting")
        self.connection.needs_reconnect = False
        self.connection.encrypted_refresh_token = "from another key"
        self.assertEqual(self.connection.status(), "Needs reconnecting (stored with a different encryption key)")
        self.connection.encrypted_client_secret = "from another key"
        self.assertIn("enter it again", self.connection.status())


class MailSyncRunTests(TestCase):
    @override
    def setUp(self) -> None:
        self.account = MailAccount.objects.create(email="me@example.com")
        self.started = datetime.datetime(2026, 12, 29, 6, 0, tzinfo=datetime.UTC)

    def test_str_and_duration(self) -> None:
        run = MailSyncRun.objects.create(account=self.account, started_at=self.started)
        self.assertEqual(str(run), "Full sync of me@example.com at 2026-12-29 06:00")
        self.assertIsNone(run.duration())
        run.finished_at = self.started + datetime.timedelta(seconds=75)
        self.assertEqual(run.duration(), datetime.timedelta(seconds=75))

    def test_stale_only_while_running(self) -> None:
        run = MailSyncRun(account=self.account, heartbeat_at=self.started)
        later = self.started + MailSyncRun.STALE_AFTER
        self.assertFalse(run.is_stale(later))
        self.assertTrue(run.is_stale(later + datetime.timedelta(seconds=1)))
        # outcome() goes by the real time.
        run.heartbeat_at = timezone.now() - MailSyncRun.STALE_AFTER - datetime.timedelta(seconds=1)
        self.assertEqual(run.outcome(), "Stopped (no heartbeat)")
        run.status = MailSyncRun.Status.FAILED
        self.assertFalse(run.is_stale(later + datetime.timedelta(seconds=1)))
        self.assertEqual(run.outcome(), "Failed")

    def test_one_running_run_per_account(self) -> None:
        MailSyncRun.objects.create(account=self.account)
        MailSyncRun.objects.create(account=self.account, status=MailSyncRun.Status.SUCCEEDED)
        MailSyncRun.objects.create(account=MailAccount.objects.create(email="other@example.com"))
        with self.assertRaises(IntegrityError):
            MailSyncRun.objects.create(account=self.account)
