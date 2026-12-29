import datetime
import json
from typing import override
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from lifetracker.core import encryption
from lifetracker.mailtracker import gmail, sync_runs
from lifetracker.mailtracker.admin import GmailConnectionForm
from lifetracker.mailtracker.models import (
    GmailConnection,
    MailAccount,
    MailAttachment,
    MailingList,
    MailLabel,
    MailMessage,
    MailSyncRun,
)
from tests.admin_helpers import staff_client
from tests.core.query_count import get_query_count
from tests.mailtracker.factories import make_message


class MailMessageAdminTests(TestCase):
    @override
    def setUp(self) -> None:
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "password"))
        self.account = MailAccount.objects.create(email="me@example.com")
        self.inbox = MailLabel.objects.create(account=self.account, label_id="INBOX", name="INBOX")
        self.with_attachment = make_message(
            self.account, "m1", subject="Invoice", from_name="Shop", from_address="shop@example.com"
        )
        self.with_attachment.labels.add(self.inbox)
        MailAttachment.objects.create(message=self.with_attachment, filename="invoice.pdf", size=1234)
        self.plain = make_message(self.account, "m2", subject="Hi", from_address="friend@example.com", is_read=True)
        self.changelist = reverse("admin:mailtracker_mailmessage_changelist")

    def _subjects(self, query: dict[str, str]) -> set[str]:
        response = self.client.get(self.changelist, query)
        self.assertEqual(response.status_code, 200)
        return {message.subject for message in response.context["cl"].result_list}

    def test_changelist_shows_sender(self) -> None:
        response = self.client.get(self.changelist)
        self.assertContains(response, "Shop &lt;shop@example.com&gt;")
        self.assertContains(response, "friend@example.com")

    def test_filters(self) -> None:
        self.assertEqual(self._subjects({"has_attachments": "yes"}), {"Invoice"})
        self.assertEqual(self._subjects({"has_attachments": "no"}), {"Hi"})
        self.assertEqual(self._subjects({"label": str(self.inbox.pk)}), {"Invoice"})
        self.assertEqual(self._subjects({"is_read__exact": "1"}), {"Hi"})
        self.assertEqual(self._subjects({"q": "shop"}), {"Invoice"})
        self.assertEqual(self._subjects({"label": "abc"}), {"Invoice", "Hi"})

    def test_mailing_list_filter(self) -> None:
        announce = MailingList.objects.create(list_id="announce.example.com", name="Announce")
        MailingList.objects.create(list_id="unused.example.com", name="Unused")
        make_message(self.account, "m3", subject="News", mailing_list=announce)
        self.assertEqual(self._subjects({"mailing_list": "none"}), {"Invoice", "Hi"})
        self.assertEqual(self._subjects({"mailing_list": "any"}), {"News"})
        self.assertEqual(self._subjects({"mailing_list": str(announce.pk)}), {"News"})
        self.assertEqual(self._subjects({"mailing_list": "abc"}), {"Invoice", "Hi", "News"})
        response = self.client.get(self.changelist)
        self.assertContains(response, f'href="?mailing_list={announce.pk}"')
        self.assertNotContains(response, ">Unused<")

    def test_open_in_gmail(self) -> None:
        url = reverse("admin:mailtracker_mailmessage_change", args=[self.with_attachment.pk])
        href = "https://mail.google.com/mail/?authuser=me%40example.com#all/m1"
        link = f'<a href="{href}" target="_blank" rel="noopener">'
        self.assertContains(self.client.get(url), link + "Open in Gmail</a>", html=True)

    def test_read_only(self) -> None:
        self.assertNotContains(self.client.get(self.changelist), "Add Mail Message")
        self.assertEqual(self.client.get(reverse("admin:mailtracker_mailmessage_add")).status_code, 403)
        url = reverse("admin:mailtracker_mailmessage_change", args=[self.with_attachment.pk])
        response = self.client.get(url)
        self.assertContains(response, "invoice.pdf")
        self.assertContains(response, "INBOX")
        self.assertNotContains(response, 'name="_save"')
        self.assertEqual(self.client.post(url, {"subject": "Changed"}).status_code, 403)
        self.with_attachment.refresh_from_db()
        self.assertEqual(self.with_attachment.subject, "Invoice")
        delete = reverse("admin:mailtracker_mailmessage_delete", args=[self.with_attachment.pk])
        self.assertEqual(self.client.get(delete).status_code, 403)

    def test_changelist_query_count_does_not_grow_with_rows(self) -> None:
        before = get_query_count(self.client, self.changelist)
        for n in range(3):
            account = MailAccount.objects.create(email=f"other{n}@example.com")
            label = MailLabel.objects.create(account=account, label_id="INBOX", name="INBOX")
            make_message(account, f"x{n}").labels.add(label)
        self.assertEqual(MailMessage.objects.count(), 5)
        self.assertEqual(get_query_count(self.client, self.changelist), before)


def _inline_management(total: int, initial: int = 0) -> dict[str, str]:
    """The Gmail connection inline's management form."""
    return {
        "gmail_connection-TOTAL_FORMS": str(total),
        "gmail_connection-INITIAL_FORMS": str(initial),
        "gmail_connection-MIN_NUM_FORMS": "0",
        "gmail_connection-MAX_NUM_FORMS": "1",
    }


class MailAccountAdminTests(TestCase):
    def test_add_account_leaves_sync_fields_alone(self) -> None:
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "password"))
        response = self.client.post(
            reverse("admin:mailtracker_mailaccount_add"),
            {
                "email": "me@example.com",
                "display_name": "Me",
                "provider": "gmail",
                "lookback_days": "14",
                "last_synced_at": "2026-12-01 09:30:00",
                "last_sync_error": "ignored",
                **_inline_management(0),
            },
        )
        self.assertEqual(response.status_code, 302)
        account = MailAccount.objects.get()
        self.assertEqual(account.lookback_days, 14)
        self.assertIsNone(account.last_synced_at)
        self.assertEqual(account.last_sync_error, "")


class GmailConnectionAdminTests(TestCase):
    @override
    def setUp(self) -> None:
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "password"))
        self.account = MailAccount.objects.create(email="me@example.com")
        self.change_url = reverse("admin:mailtracker_mailaccount_change", args=[self.account.pk])
        self.connect_url = reverse("admin:mailtracker_mailaccount_gmail_connect", args=[self.account.pk])
        self.callback_url = reverse("admin:mailtracker_mailaccount_gmail_callback")
        # Saving a new client ID or secret has Google check it.
        patcher = mock.patch.object(gmail, "check_client")
        self.check_client = patcher.start()
        self.addCleanup(patcher.stop)

    def _post(self, connection: dict[str, object], *, initial: int = 0) -> None:
        data: dict[str, object] = {
            "email": self.account.email,
            "display_name": "",
            "provider": "gmail",
            "lookback_days": "7",
            **_inline_management(1, initial),
        }
        data |= {f"gmail_connection-0-{name}": value for name, value in connection.items()}
        response = self.client.post(self.change_url, data)
        self.assertEqual(response.status_code, 302, response.context and response.context["errors"])

    def _connected(self) -> GmailConnection:
        connection = GmailConnection(account=self.account, client_id="client-1")
        connection.set_client_secret("secret-1")
        connection.save()
        return connection

    def test_callback_url(self) -> None:
        self.assertEqual(self.callback_url, "/admin/mailtracker/mailaccount/gmail/callback/")

    def test_enter_client_typed(self) -> None:
        self._post({"client_id": "client-1", "project_id": "proj", "client_secret": "secret-1"})
        connection = GmailConnection.objects.get()
        self.assertEqual((connection.client_id, connection.project_id), ("client-1", "proj"))
        self.assertEqual(connection.client_secret(), "secret-1")
        self.assertNotIn("secret-1", connection.encrypted_client_secret)

        response = self.client.get(self.change_url)
        self.assertNotContains(response, "secret-1")
        self.assertContains(response, "https://console.cloud.google.com/auth/clients/client-1?project=proj")
        self.assertContains(response, f'href="{self.connect_url}">Connect</a>')
        self.assertContains(response, f"<code>{self.callback_url}</code>")

    def test_saving_client_checks_it_with_google(self) -> None:
        self._post({"client_id": "client-1", "client_secret": "secret-1"})
        self.check_client.assert_called_once_with("client-1", "secret-1")
        self.check_client.reset_mock()
        connection = GmailConnection.objects.get()
        self._post(
            {"id": connection.pk, "account": self.account.pk, "client_id": "client-1", "project_id": "p"}, initial=1
        )
        self.check_client.assert_not_called()

    def test_form_save_without_commit(self) -> None:
        form = GmailConnectionForm(
            {"client_id": "client-1", "client_secret": "secret-1"}, instance=GmailConnection(account=self.account)
        )
        self.assertTrue(form.is_valid(), form.errors)
        connection = form.save(commit=False)
        self.assertEqual(connection.client_secret(), "secret-1")
        self.assertFalse(GmailConnection.objects.exists())

    def test_client_google_rejects_is_not_saved(self) -> None:
        cases = [
            (gmail.ClientRejectedError("invalid_client: Unauthorized"), "Google rejected this client ID and secret"),
            (gmail.TokenError("down"), "Couldn&#x27;t check the client ID and secret"),
        ]
        for error, message in cases:
            with self.subTest(message):
                self.check_client.side_effect = error
                data = {
                    "email": self.account.email,
                    "provider": "gmail",
                    "lookback_days": "7",
                    **_inline_management(1),
                    "gmail_connection-0-client_id": "client-1",
                    "gmail_connection-0-client_secret": "wrong",
                }
                self.assertContains(self.client.post(self.change_url, data), message)
        self.assertFalse(GmailConnection.objects.exists())

    def test_blank_secret_keeps_stored_one(self) -> None:
        connection = self._connected()
        connection.set_refresh_token("refresh-1")
        connection.save()
        self._post(
            {
                "id": connection.pk,
                "account": self.account.pk,
                "client_id": "client-1",
                "project_id": "proj",
                "client_secret": "",
            },
            initial=1,
        )
        connection.refresh_from_db()
        self.assertEqual((connection.project_id, connection.client_secret()), ("proj", "secret-1"))
        self.assertEqual(connection.refresh_token(), "refresh-1")

    def test_new_client_id_drops_refresh_token(self) -> None:
        connection = self._connected()
        connection.set_refresh_token("refresh-1")
        connection.needs_reconnect = True
        connection.save()
        self._post(
            {"id": connection.pk, "account": self.account.pk, "client_id": "client-2", "client_secret": "secret-2"},
            initial=1,
        )
        connection.refresh_from_db()
        self.assertEqual((connection.client_id, connection.client_secret()), ("client-2", "secret-2"))
        self.assertEqual(connection.refresh_token(), "")
        self.assertFalse(connection.needs_reconnect)

    def test_new_client_id_needs_its_secret(self) -> None:
        connection = self._connected()
        data = {
            "email": self.account.email,
            "provider": "gmail",
            "lookback_days": "7",
            **_inline_management(1, 1),
            "gmail_connection-0-id": str(connection.pk),
            "gmail_connection-0-account": str(self.account.pk),
            "gmail_connection-0-client_id": "client-2",
        }
        self.assertContains(self.client.post(self.change_url, data), "Enter the new client&#x27;s secret too.")
        connection.refresh_from_db()
        self.assertEqual(connection.client_id, "client-1")

    def test_enter_client_from_file(self) -> None:
        content = json.dumps({"web": {"client_id": "client-f", "client_secret": "secret-f", "project_id": "proj-f"}})
        upload = SimpleUploadedFile("client_secret_client-f.json", content.encode(), "application/json")
        self._post({"client_id": "typed", "client_secret_file": upload})
        connection = GmailConnection.objects.get()
        self.assertEqual((connection.client_id, connection.project_id), ("client-f", "proj-f"))
        self.assertEqual(connection.client_secret(), "secret-f")

    def test_rejects_bad_file(self) -> None:
        installed = json.dumps({"installed": {"client_id": "c", "client_secret": "s"}}).encode()
        big = b" " * (gmail.MAX_CLIENT_SECRET_FILE_SIZE + 1)
        for content, message in [(installed, "Not a Web application client"), (big, "Too big")]:
            with self.subTest(message):
                data = {
                    "email": self.account.email,
                    "provider": "gmail",
                    "lookback_days": "7",
                    **_inline_management(1),
                    "gmail_connection-0-client_secret_file": SimpleUploadedFile("c.json", content),
                }
                response = self.client.post(self.change_url, data)
                self.assertContains(response, message)
        self.assertFalse(GmailConnection.objects.exists())

    def test_status_in_changelist(self) -> None:
        other = MailAccount.objects.create(email="other@example.com")
        connection = self._connected()
        connection.set_refresh_token("refresh-1")
        connection.save()
        GmailConnection.objects.create(account=other, client_id="c", needs_reconnect=True, encrypted_refresh_token="x")
        response = self.client.get(reverse("admin:mailtracker_mailaccount_changelist"))
        self.assertContains(response, "Connected")
        self.assertContains(response, "Needs reconnecting")

    def test_no_connect_button_without_client(self) -> None:
        self.assertContains(self.client.get(self.change_url), "Save a client ID and client secret, then connect.")
        GmailConnection.objects.create(account=self.account, client_id="client-1")
        response = self.client.get(self.change_url)
        self.assertContains(response, "Save a client ID and client secret, then connect.")
        self.assertNotContains(response, self.connect_url)

    def test_connect_needs_client(self) -> None:
        response = self.client.get(self.connect_url)
        self.assertRedirects(response, self.change_url)
        self.assertNotIn("_mailtracker_gmail_oauth", self.client.session)

    def test_connect_with_secret_from_other_key(self) -> None:
        GmailConnection.objects.create(account=self.account, client_id="c", encrypted_client_secret="garbage")
        response = self.client.get(self.connect_url, follow=True)
        self.assertContains(response, "different encryption key")

    def _connect(self) -> str:
        """Start connecting, returning the state Google is to send back."""
        response = self.client.get(self.connect_url)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(gmail.AUTH_URI))
        pending = self.client.session["_mailtracker_gmail_oauth"]
        self.assertEqual(pending["account_id"], self.account.pk)
        self.assertIn("redirect_uri=http%3A%2F%2Ftestserver%2Fadmin%2Fmailtracker%2F", response["Location"])
        return str(pending["state"])

    def test_connect_and_callback(self) -> None:
        connection = self._connected()
        state = self._connect()
        with mock.patch.object(gmail, "finish", return_value="refresh-9") as finish:
            response = self.client.get(self.callback_url, {"state": state, "code": "the-code"}, follow=True)
        self.assertRedirects(response, self.change_url)
        self.assertContains(response, "Connected me@example.com to Gmail.")
        self.assertContains(response, f'href="{self.connect_url}">Reconnect</a>')
        args = finish.call_args.args
        self.assertEqual(args[1], "http://testserver" + self.callback_url)
        self.assertEqual(args[3], "the-code")
        connection.refresh_from_db()
        self.assertEqual(connection.refresh_token(), "refresh-9")
        self.assertIsNotNone(connection.connected_at)
        self.assertEqual(connection.status(), "Connected")
        self.assertNotIn("_mailtracker_gmail_oauth", self.client.session)

    def test_callback_rejects_wrong_or_reused_state(self) -> None:
        self._connected()
        self._connect()
        with mock.patch.object(gmail, "finish", side_effect=AssertionError("finished")):
            response = self.client.get(self.callback_url, {"state": "forged", "code": "c"}, follow=True)
            self.assertContains(response, "wasn&#x27;t started here")
            # The forged try used up the pending authorization.
            self.assertNotIn("_mailtracker_gmail_oauth", self.client.session)

    def test_callback_failures(self) -> None:
        self._connected()
        cases: list[tuple[dict[str, str], object, str]] = [
            ({"error": "access_denied"}, None, "Google didn&#x27;t grant access: access_denied"),
            ({}, None, "Connecting failed"),
            ({"code": "c"}, gmail.ConnectError("Access was granted for else@example.com"), "else@example.com"),
            ({"code": "c"}, encryption.DecryptionError(), "different encryption key"),
        ]
        for query, error, message in cases:
            with self.subTest(message), mock.patch.object(gmail, "finish", side_effect=error):
                state = self._connect()
                response = self.client.get(self.callback_url, {"state": state, **query}, follow=True)
                self.assertRedirects(response, self.change_url)
                self.assertContains(response, message)
        self.assertEqual(GmailConnection.objects.get().refresh_token(), "")

    def test_staff_without_change_permission_cannot_connect(self) -> None:
        self._connected()
        client = staff_client("viewer", "view_mailaccount")
        self.assertEqual(client.get(self.connect_url).status_code, 403)


class SyncViewTests(TestCase):
    @override
    def setUp(self) -> None:
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "password"))
        self.account = MailAccount.objects.create(email="me@example.com", lookback_days=7)
        self.change_url = reverse("admin:mailtracker_mailaccount_change", args=[self.account.pk])
        self.sync_url = reverse("admin:mailtracker_mailaccount_sync", args=[self.account.pk])

    def _connect(self) -> GmailConnection:
        connection = GmailConnection(account=self.account, client_id="client-1")
        connection.set_client_secret("secret-1")
        connection.set_refresh_token("refresh-1")
        connection.save()
        return connection

    def test_change_page_links_to_sync(self) -> None:
        self.assertContains(self.client.get(self.change_url), f'href="{self.sync_url}"')

    def test_needs_connection(self) -> None:
        response = self.client.get(self.sync_url, follow=True)
        self.assertRedirects(response, self.change_url)
        self.assertContains(response, "Connect the account before syncing it (Not connected)")

    def test_form_defaults_to_accounts_lookback(self) -> None:
        self._connect()
        response = self.client.get(self.sync_url)
        self.assertContains(response, 'name="lookback_days" value="7"')
        self.assertContains(response, "Never synced")
        self.assertContains(response, "This sync will be full")

    def test_form_shows_running_sync(self) -> None:
        self._connect()
        self.account.sync_cursor = "h1"
        self.account.save()
        run = MailSyncRun.objects.create(account=self.account)
        response = self.client.get(self.sync_url)
        self.assertContains(response, reverse("admin:mailtracker_mailsyncrun_change", args=[run.pk]))
        self.assertNotContains(response, "This sync will be full")

    def test_sync_starts_in_background(self) -> None:
        connection = self._connect()
        run = MailSyncRun.objects.create(account=self.account, status=MailSyncRun.Status.SUCCEEDED)
        with (
            mock.patch.object(sync_runs, "start", return_value=(run, True)) as start,
            mock.patch("lifetracker.mailtracker.admin.GmailAdapter") as adapter,
        ):
            response = self.client.post(self.sync_url, {"lookback_days": "30", "full": "on"})
            (account, connect), options = start.call_args
            connect()
        self.assertRedirects(response, reverse("admin:mailtracker_mailsyncrun_change", args=[run.pk]))
        self.assertEqual((account, options), (self.account, {"full": True, "lookback_days": 30}))
        adapter.assert_called_once_with(connection)

    def test_sync_already_running(self) -> None:
        self._connect()
        run = MailSyncRun.objects.create(account=self.account)
        with mock.patch.object(sync_runs, "start", return_value=(run, False)):
            response = self.client.post(self.sync_url, {"lookback_days": "7"}, follow=True)
        self.assertContains(response, "A sync of me@example.com is already running.")

    def test_invalid_lookback(self) -> None:
        self._connect()
        with mock.patch.object(sync_runs, "start") as start:
            response = self.client.post(self.sync_url, {"lookback_days": "0"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(start.called)

    def test_staff_without_change_permission_cannot_sync(self) -> None:
        self._connect()
        client = staff_client("viewer", "view_mailaccount")
        self.assertNotContains(client.get(self.change_url), self.sync_url)
        self.assertEqual(client.post(self.sync_url, {"lookback_days": "7"}).status_code, 403)


class MailSyncRunAdminTests(TestCase):
    @override
    def setUp(self) -> None:
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "password"))
        self.account = MailAccount.objects.create(email="me@example.com")
        started = timezone.now() - datetime.timedelta(minutes=5)
        self.done = MailSyncRun.objects.create(
            account=self.account,
            status=MailSyncRun.Status.SUCCEEDED,
            started_at=started,
            finished_at=started + datetime.timedelta(seconds=125),
            to_fetch=10,
            fetched=10,
            new=3,
            updated=7,
            gone=1,
            quota_units=200,
            wait_seconds=88.74,
        )

    def _page(self, run: MailSyncRun) -> str:
        return reverse("admin:mailtracker_mailsyncrun_change", args=[run.pk])

    def _account_page(self) -> str:
        return reverse("admin:mailtracker_mailaccount_change", args=[self.account.pk])

    def test_account_page_lists_recent_runs(self) -> None:
        for _ in range(5):
            MailSyncRun.objects.create(account=self.account, status=MailSyncRun.Status.FAILED)
        response = self.client.get(self._account_page())
        # The five newest only.
        self.assertNotContains(response, self._page(self.done))
        self.assertContains(response, "<td>Failed</td>", count=5)
        self.assertContains(response, f"?account__id__exact={self.account.pk}")

    def test_account_page_shows_result_and_duration(self) -> None:
        response = self.client.get(self._account_page())
        self.assertContains(response, self._page(self.done))
        self.assertContains(response, "3 new, 7 updated, 1 gone")
        self.assertContains(response, "2 min 5 s")

    def test_add_page_has_no_syncs(self) -> None:
        response = self.client.get(reverse("admin:mailtracker_mailaccount_add"))
        self.assertContains(response, "Recent syncs")
        self.assertNotContains(response, "Never synced.")

    def test_account_never_synced(self) -> None:
        self.done.delete()
        self.assertContains(self.client.get(self._account_page()), "Never synced.")

    def test_finished_run_page(self) -> None:
        response = self.client.get(self._page(self.done))
        self.assertContains(response, "Succeeded")
        self.assertContains(response, "10 of 10 messages fetched")
        self.assertContains(response, "<label>Waited:</label>", html=True)
        self.assertContains(response, '<div class="readonly">1 min 29 s</div>', html=True)
        self.assertNotContains(response, 'http-equiv="refresh"')
        self.assertNotContains(response, 'name="_save"')

    def test_running_run_page_refreshes(self) -> None:
        running = MailSyncRun.objects.create(account=self.account, to_fetch=10, fetched=4)
        response = self.client.get(self._page(running))
        self.assertContains(response, '<meta http-equiv="refresh" content="3">', html=True)
        self.assertContains(response, "4 of 10 messages fetched")
        changelist = self.client.get(reverse("admin:mailtracker_mailsyncrun_changelist"))
        self.assertContains(changelist, "4 of 10 fetched")
        self.assertContains(changelist, "Running")

    def test_stale_run_page_stops_refreshing(self) -> None:
        heartbeat = timezone.now() - MailSyncRun.STALE_AFTER * 2
        stale = MailSyncRun.objects.create(account=self.account, heartbeat_at=heartbeat)
        response = self.client.get(self._page(stale))
        self.assertContains(response, "Stopped (no heartbeat)")
        self.assertNotContains(response, 'http-equiv="refresh"')

    def test_read_only(self) -> None:
        changelist = self.client.get(reverse("admin:mailtracker_mailsyncrun_changelist"))
        self.assertContains(changelist, "2 min 5 s")
        self.assertNotContains(changelist, "Add Mail Sync Run")
        self.assertEqual(self.client.post(self._page(self.done), {"new": "9"}).status_code, 403)


class MailLabelAdminTests(TestCase):
    @override
    def setUp(self) -> None:
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "password"))
        self.account = MailAccount.objects.create(email="me@example.com")
        self.inbox = MailLabel.objects.create(account=self.account, label_id="INBOX", name="INBOX", type="system")
        MailLabel.objects.create(account=self.account, label_id="Label_1", name="Work")
        for name in ("m1", "m2"):
            make_message(self.account, name).labels.add(self.inbox)
        self.changelist = reverse("admin:mailtracker_maillabel_changelist")

    def test_changelist_counts_and_links_messages(self) -> None:
        response = self.client.get(self.changelist, {"has_messages": "all"})
        messages_url = reverse("admin:mailtracker_mailmessage_changelist")
        self.assertContains(response, f'<a href="{messages_url}?label={self.inbox.pk}">2</a>', html=True)
        self.assertContains(response, f'<a href="{messages_url}?label=', count=2)
        self.assertContains(response, "Work")

    def _names(self, query: dict[str, str]) -> set[str]:
        response = self.client.get(self.changelist, query)
        self.assertEqual(response.status_code, 200)
        return {label.name for label in response.context["cl"].result_list}

    def test_hides_labels_without_messages_unless_asked(self) -> None:
        self.assertEqual(self._names({}), {"INBOX"})
        self.assertEqual(self._names({"has_messages": "yes"}), {"INBOX"})
        self.assertEqual(self._names({"has_messages": "no"}), {"Work"})
        self.assertEqual(self._names({"has_messages": "all"}), {"INBOX", "Work"})
        response = self.client.get(self.changelist)
        self.assertContains(response, '<li class="selected"><a href="?has_messages=yes">Yes</a></li>', html=True)
        # Its own "All", not the usual one that drops the parameter.
        self.assertContains(response, '<li><a href="?has_messages=all">All</a></li>', html=True)

    def test_latest_message(self) -> None:
        latest = datetime.datetime(2026, 12, 20, 1, 0, tzinfo=datetime.UTC)
        make_message(self.account, "m3", received_at=latest, gone=True).labels.add(self.inbox)
        response = self.client.get(self.changelist)
        self.assertEqual(response.context["cl"].result_list[0].latest_message, latest)
        self.assertContains(response, '<a href="/admin/mailtracker/mailmessage/?label=', count=1)
        self.assertEqual(response.context["cl"].result_list[0].message_count, 3)

    def test_read_only(self) -> None:
        self.assertNotContains(self.client.get(self.changelist), "Add Mail Label")
        url = reverse("admin:mailtracker_maillabel_change", args=[self.inbox.pk])
        response = self.client.get(url)
        self.assertContains(response, "INBOX")
        self.assertNotContains(response, 'name="_save"')
        self.assertEqual(self.client.post(url, {"name": "Changed"}).status_code, 403)

    def test_changelist_query_count_does_not_grow_with_rows(self) -> None:
        one = get_query_count(self.client, self.changelist)
        other = MailAccount.objects.create(email="other@example.com")
        for i in range(3):
            MailLabel.objects.create(account=other, label_id=f"L{i}", name=f"L{i}")
        self.assertEqual(get_query_count(self.client, self.changelist), one)


class MailingListAdminTests(TestCase):
    @override
    def setUp(self) -> None:
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "password"))
        account = MailAccount.objects.create(email="me@example.com")
        other = MailAccount.objects.create(email="other@example.com")
        self.announce = MailingList.objects.create(list_id="announce.example.com", name="Announce")
        MailingList.objects.create(list_id="old.example.com")
        make_message(account, "m1", mailing_list=self.announce)
        self.latest = datetime.datetime(2026, 12, 20, 1, 0, tzinfo=datetime.UTC)
        make_message(other, "m2", mailing_list=self.announce, received_at=self.latest)
        self.changelist = reverse("admin:mailtracker_mailinglist_changelist")

    def test_changelist(self) -> None:
        response = self.client.get(self.changelist)
        messages_url = reverse("admin:mailtracker_mailmessage_changelist")
        self.assertContains(response, f'<a href="{messages_url}?mailing_list={self.announce.pk}">2</a>', html=True)
        self.assertContains(response, "announce.example.com")
        self.assertNotContains(response, "old.example.com")
        [row] = response.context["cl"].result_list
        self.assertEqual(row.latest_message, self.latest)
        self.assertContains(self.client.get(self.changelist, {"has_messages": "no"}), "old.example.com")

    def test_read_only(self) -> None:
        self.assertNotContains(self.client.get(self.changelist), "Add Mailing List")
        url = reverse("admin:mailtracker_mailinglist_change", args=[self.announce.pk])
        self.assertContains(self.client.get(url), "announce.example.com")
        self.assertEqual(self.client.post(url, {"name": "Changed"}).status_code, 403)

    def test_changelist_query_count_does_not_grow_with_rows(self) -> None:
        one = get_query_count(self.client, self.changelist)
        account = MailAccount.objects.get(email="me@example.com")
        for i in range(3):
            make_message(account, f"x{i}", mailing_list=MailingList.objects.create(list_id=f"l{i}.example.com"))
        self.assertEqual(get_query_count(self.client, self.changelist), one)
