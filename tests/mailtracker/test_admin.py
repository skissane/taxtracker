from typing import override

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from lifetracker.mailtracker.models import MailAccount, MailAttachment, MailLabel, MailMessage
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
            },
        )
        self.assertEqual(response.status_code, 302)
        account = MailAccount.objects.get()
        self.assertEqual(account.lookback_days, 14)
        self.assertIsNone(account.last_synced_at)
        self.assertEqual(account.last_sync_error, "")
