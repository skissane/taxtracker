"""Tests for the REST API's mail tracker endpoints (mailtracker/api.py)."""

import datetime
from typing import Any, override

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from lifetracker.mailtracker.models import (
    GmailConnection,
    MailAccount,
    MailAttachment,
    MailingList,
    MailLabel,
    MailSyncRun,
)
from tests.mailtracker.factories import WHEN, make_message


class MailTrackerAPITests(TestCase):
    @override
    def setUp(self) -> None:
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "password"))
        self.account = MailAccount.objects.create(email="me@example.com", display_name="Me")
        self.other = MailAccount.objects.create(email="other@example.com")
        self.inbox = MailLabel.objects.create(account=self.account, label_id="INBOX", name="INBOX", type="system")
        self.work = MailLabel.objects.create(account=self.account, label_id="Label_1", name="Work")
        self.old = make_message(
            self.account,
            "m1",
            subject="Old",
            to=[{"name": "Me", "address": "me@example.com"}],
            date_header=WHEN,
        )
        self.old.labels.add(self.work, self.inbox)
        self.new = make_message(self.other, "m2", subject="New", received_at=WHEN + datetime.timedelta(days=1))
        self.attachment = MailAttachment.objects.create(message=self.old, filename="a.pdf", mime_type="application/pdf")

    def _get(self, name: str, *args: int, **query: str | int) -> Any:
        response = self.client.get(reverse(f"api:{name}", args=args), query)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_accounts(self) -> None:
        body = self._get("list_mail_accounts")
        self.assertEqual(
            body,
            {
                "count": 2,
                "items": [self._get("get_mail_account", self.account.pk), self._get("get_mail_account", self.other.pk)],
            },
        )
        self.assertEqual(
            self._get("get_mail_account", self.account.pk),
            {
                "id": self.account.pk,
                "email": "me@example.com",
                "provider": "gmail",
                "display_name": "Me",
                "lookback_days": 7,
                "last_synced_at": None,
                "last_sync_error": "",
            },
        )
        self.assertEqual(self.client.get(reverse("api:get_mail_account", args=[999])).status_code, 404)

    def test_labels(self) -> None:
        body = self._get("list_mail_labels", account_id=self.account.pk)
        self.assertEqual([item["name"] for item in body["items"]], ["INBOX", "Work"])
        self.assertEqual(
            body["items"][0],
            {
                "id": self.inbox.pk,
                "account_id": self.account.pk,
                "label_id": "INBOX",
                "name": "INBOX",
                "type": "system",
            },
        )
        self.assertEqual(self._get("list_mail_labels", account_id=self.other.pk), {"count": 0, "items": []})
        self.assertEqual(self._get("list_mail_labels")["count"], 2)

    def test_messages(self) -> None:
        body = self._get("list_mail_messages")
        self.assertEqual([item["subject"] for item in body["items"]], ["New", "Old"])
        self.assertEqual(self._get("list_mail_messages", account_id=self.other.pk)["count"], 1)
        only = self._get("list_mail_messages", limit=1, offset=1)
        self.assertEqual(only["count"], 2)
        message = self._get("get_mail_message", self.old.pk)
        self.assertEqual(only["items"][0], message)
        self.assertEqual(message["labels"], sorted([self.inbox.pk, self.work.pk]))
        self.assertEqual(message["to"], [{"name": "Me", "address": "me@example.com"}])
        self.assertEqual(message["date_header"], "2026-12-01T09:30:00Z")
        self.assertEqual(self.client.get(reverse("api:get_mail_message", args=[999])).status_code, 404)

    def test_mailing_lists(self) -> None:
        news = MailingList.objects.create(list_id="news.example.com", name="News", name_received_at=WHEN)
        MailingList.objects.create(list_id="alerts.example.com", name="Alerts")
        self.new.list_id_header = "News <news.example.com>"
        self.new.mailing_list = news
        self.new.list_unsubscribe = "<mailto:leave@example.com>"
        self.new.save()
        body = self._get("list_mailing_lists")
        self.assertEqual([item["name"] for item in body["items"]], ["Alerts", "News"])
        self.assertEqual(body["items"][1], {"id": news.pk, "list_id": "news.example.com", "name": "News"})
        message = self._get("get_mail_message", self.new.pk)
        self.assertEqual(
            (message["mailing_list_id"], message["list_id_header"], message["list_unsubscribe"]),
            (news.pk, "News <news.example.com>", "<mailto:leave@example.com>"),
        )
        self.assertIsNone(self._get("get_mail_message", self.old.pk)["mailing_list_id"])

    def test_attachments(self) -> None:
        self.assertEqual(
            self._get("list_mail_attachments", message_id=self.old.pk),
            {
                "count": 1,
                "items": [
                    {
                        "id": self.attachment.pk,
                        "message_id": self.old.pk,
                        "filename": "a.pdf",
                        "mime_type": "application/pdf",
                        "size": None,
                    }
                ],
            },
        )
        self.assertEqual(self._get("list_mail_attachments", message_id=self.new.pk)["count"], 0)
        self.assertEqual(self._get("list_mail_attachments")["count"], 1)

    def test_gmail_connections_never_include_secrets(self) -> None:
        connection = GmailConnection(account=self.account, client_id="client-1", project_id="proj", connected_at=WHEN)
        connection.set_client_secret("secret-1")
        connection.set_refresh_token("refresh-1")
        connection.save()
        GmailConnection.objects.create(account=self.other, needs_reconnect=True)
        expected = {
            "id": connection.pk,
            "account_id": self.account.pk,
            "client_id": "client-1",
            "project_id": "proj",
            "connected_at": "2026-12-01T09:30:00Z",
            "needs_reconnect": False,
        }
        body = self._get("list_gmail_connections")
        self.assertEqual(body["count"], 2)
        self.assertEqual(body["items"][0], expected)
        self.assertTrue(body["items"][1]["needs_reconnect"])
        self.assertEqual(self._get("get_gmail_connection", connection.pk), expected)
        response = self.client.get(reverse("api:list_gmail_connections"))
        self.assertNotIn(connection.encrypted_client_secret, response.content.decode())
        self.assertNotIn(connection.encrypted_refresh_token, response.content.decode())

    def test_sync_runs(self) -> None:
        started = WHEN + datetime.timedelta(days=2)
        older = MailSyncRun.objects.create(
            account=self.account,
            status=MailSyncRun.Status.SUCCEEDED,
            started_at=WHEN,
            finished_at=WHEN + datetime.timedelta(minutes=2),
            heartbeat_at=WHEN,
            to_fetch=5,
            fetched=5,
            new=2,
            updated=3,
            quota_units=100,
            wait_seconds=1.5,
        )
        newer = MailSyncRun.objects.create(account=self.other, started_at=started, heartbeat_at=started)
        body = self._get("list_mail_sync_runs")
        self.assertEqual([item["id"] for item in body["items"]], [newer.pk, older.pk])
        self.assertEqual(
            self._get("get_mail_sync_run", older.pk),
            {
                "id": older.pk,
                "account_id": self.account.pk,
                "kind": "full",
                "lookback_days": None,
                "status": "succeeded",
                "started_at": "2026-12-01T09:30:00Z",
                "finished_at": "2026-12-01T09:32:00Z",
                "heartbeat_at": "2026-12-01T09:30:00Z",
                "to_fetch": 5,
                "fetched": 5,
                "new": 2,
                "updated": 3,
                "gone": 0,
                "quota_units": 100,
                "wait_seconds": 1.5,
                "error": "",
            },
        )
        self.assertEqual(self._get("list_mail_sync_runs", account_id=self.account.pk)["count"], 1)
        self.assertEqual(self.client.get(reverse("api:get_mail_sync_run", args=[999])).status_code, 404)
